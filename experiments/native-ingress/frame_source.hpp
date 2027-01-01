#pragma once

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <exception>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace ingress {

struct FrameRecord {
    std::uint64_t frame_id;
    double timestamp;
};

enum class SourceState {
    new_source,
    starting,
    running,
    stopping,
    stopped,
};

struct SourceDiagnostics {
    std::size_t capacity;
    std::size_t queue_depth;
    std::size_t accepted;
    std::size_t transferred;
    std::size_t rejected;
    std::size_t active_producers;
    std::size_t waiting_admissions;
    std::size_t peak_waiting_admissions;
    std::string state;
};

class SyntheticFrameSource {
public:
    SyntheticFrameSource(
        std::size_t capacity,
        std::size_t producer_count,
        std::size_t frames_per_producer,
        int startup_failure_after = -1
    )
        : capacity_(capacity),
          producer_count_(producer_count),
          frames_per_producer_(frames_per_producer),
          startup_failure_after_(startup_failure_after),
          epoch_(std::chrono::steady_clock::now()) {
        if (capacity_ == 0) {
            throw std::invalid_argument("capacity must be positive");
        }
        if (producer_count_ == 0) {
            throw std::invalid_argument("producer_count must be positive");
        }
        if (startup_failure_after_ < -1) {
            throw std::invalid_argument("startup_failure_after must be -1 or greater");
        }
    }

    SyntheticFrameSource(const SyntheticFrameSource&) = delete;
    SyntheticFrameSource& operator=(const SyntheticFrameSource&) = delete;

    ~SyntheticFrameSource() { stop(); }

    void start() {
        std::vector<std::thread> attempted;
        std::exception_ptr startup_failure;
        {
            std::unique_lock<std::mutex> lock(mutex_);
            if (state_ != SourceState::new_source) {
                throw std::runtime_error("source can only be started once");
            }
            state_ = SourceState::starting;
            try {
                for (std::size_t index = 0; index < producer_count_; ++index) {
                    if (startup_failure_after_ >= 0
                        && static_cast<std::size_t>(startup_failure_after_) == index) {
                        throw std::runtime_error("synthetic producer startup failure");
                    }
                    ++active_producers_;
                    try {
                        attempted.emplace_back(&SyntheticFrameSource::produce, this);
                    } catch (...) {
                        --active_producers_;
                        throw;
                    }
                }
                threads_.swap(attempted);
                state_ = SourceState::running;
                changed_.notify_all();
                return;
            } catch (...) {
                startup_failure = std::current_exception();
                state_ = SourceState::stopping;
                stopping_ = true;
                changed_.notify_all();
            }
        }

        for (auto& thread : attempted) {
            if (thread.joinable()) {
                thread.join();
            }
        }
        {
            std::lock_guard<std::mutex> lock(mutex_);
            threads_.clear();
            state_ = SourceState::stopped;
            changed_.notify_all();
        }
        std::rethrow_exception(startup_failure);
    }

    std::optional<FrameRecord> take() {
        std::unique_lock<std::mutex> lock(mutex_);
        changed_.wait(lock, [&] {
            return !records_.empty() || stopping_
                || state_ == SourceState::stopped;
        });
        if (records_.empty()) {
            return std::nullopt;
        }
        FrameRecord record = records_.front();
        records_.pop_front();
        ++transferred_;
        changed_.notify_all();
        return record;
    }

    bool wait_for_blocked_admission(int timeout_ms) {
        if (timeout_ms < 0) {
            throw std::invalid_argument("timeout_ms must not be negative");
        }
        std::unique_lock<std::mutex> lock(mutex_);
        return changed_.wait_for(
            lock,
            std::chrono::milliseconds(timeout_ms),
            [&] { return waiting_admissions_ != 0 || stopping_; }
        );
    }

    bool wait_for_quiescence(int timeout_ms) {
        if (timeout_ms < 0) {
            throw std::invalid_argument("timeout_ms must not be negative");
        }
        std::unique_lock<std::mutex> lock(mutex_);
        return changed_.wait_for(
            lock,
            std::chrono::milliseconds(timeout_ms),
            [&] { return active_producers_ == 0; }
        );
    }

    void stop() {
        bool owns_shutdown = false;
        {
            std::unique_lock<std::mutex> lock(mutex_);
            if (state_ == SourceState::stopped) {
                return;
            }
            if (state_ == SourceState::stopping) {
                changed_.wait(lock, [&] { return state_ == SourceState::stopped; });
                return;
            }
            if (state_ == SourceState::new_source) {
                state_ = SourceState::stopped;
                stopping_ = true;
                changed_.notify_all();
                return;
            }
            state_ = SourceState::stopping;
            stopping_ = true;
            changed_.notify_all();
            owns_shutdown = true;
        }

        if (owns_shutdown) {
            for (auto& thread : threads_) {
                if (thread.joinable()) {
                    thread.join();
                }
            }
            {
                std::lock_guard<std::mutex> lock(mutex_);
                threads_.clear();
                state_ = SourceState::stopped;
                changed_.notify_all();
            }
        }
    }

    SourceDiagnostics diagnostics() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return {
            capacity_,
            records_.size(),
            accepted_,
            transferred_,
            rejected_,
            active_producers_,
            waiting_admissions_,
            peak_waiting_admissions_,
            state_name(),
        };
    }

private:
    void produce() {
        for (std::size_t frame = 0; frame < frames_per_producer_; ++frame) {
            if (!admit()) {
                break;
            }
        }
        {
            std::lock_guard<std::mutex> lock(mutex_);
            --active_producers_;
            changed_.notify_all();
        }
    }

    bool admit() {
        std::unique_lock<std::mutex> lock(mutex_);
        changed_.wait(lock, [&] {
            return state_ == SourceState::running
                || state_ == SourceState::stopping
                || state_ == SourceState::stopped;
        });
        if (stopping_) {
            ++rejected_;
            return false;
        }

        if (records_.size() >= capacity_) {
            ++waiting_admissions_;
            peak_waiting_admissions_ = std::max(
                peak_waiting_admissions_, waiting_admissions_
            );
            changed_.wait(lock, [&] { return records_.size() < capacity_ || stopping_; });
            --waiting_admissions_;
            if (stopping_) {
                ++rejected_;
                changed_.notify_all();
                return false;
            }
        }

        const auto now = std::chrono::steady_clock::now();
        records_.push_back({
            next_frame_id_++,
            std::chrono::duration<double>(now - epoch_).count(),
        });
        ++accepted_;
        changed_.notify_all();
        return true;
    }

    std::string state_name() const {
        switch (state_) {
        case SourceState::new_source:
            return "new";
        case SourceState::starting:
            return "starting";
        case SourceState::running:
            return "running";
        case SourceState::stopping:
            return "stopping";
        case SourceState::stopped:
            return "stopped";
        }
        throw std::logic_error("unknown source state");
    }

    const std::size_t capacity_;
    const std::size_t producer_count_;
    const std::size_t frames_per_producer_;
    const int startup_failure_after_;
    const std::chrono::steady_clock::time_point epoch_;
    mutable std::mutex mutex_;
    std::condition_variable changed_;
    SourceState state_ = SourceState::new_source;
    bool stopping_ = false;
    std::deque<FrameRecord> records_;
    std::vector<std::thread> threads_;
    std::uint64_t next_frame_id_ = 0;
    std::size_t accepted_ = 0;
    std::size_t transferred_ = 0;
    std::size_t rejected_ = 0;
    std::size_t active_producers_ = 0;
    std::size_t waiting_admissions_ = 0;
    std::size_t peak_waiting_admissions_ = 0;
};

} // namespace ingress
