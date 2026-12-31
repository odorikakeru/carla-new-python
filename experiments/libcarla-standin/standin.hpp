#pragma once

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <vector>

namespace standin {

struct EpisodeState {
    std::mutex mutex;
    bool open = true;
    std::atomic<int> destroyed_actors{0};
};

class Actor {
public:
    explicit Actor(const std::shared_ptr<EpisodeState>& episode) : episode_(episode) {}

    ~Actor() {
        if (auto episode = episode_.lock()) {
            episode->destroyed_actors.fetch_add(1, std::memory_order_relaxed);
        }
    }

    int increment() {
        auto episode = lock_episode();
        std::lock_guard<std::mutex> guard(episode->mutex);
        check_valid(*episode);
        return ++value_;
    }

    int value() const {
        auto episode = lock_episode();
        std::lock_guard<std::mutex> guard(episode->mutex);
        check_valid(*episode);
        return value_;
    }

    void destroy() {
        auto episode = lock_episode();
        std::lock_guard<std::mutex> guard(episode->mutex);
        check_valid(*episode);
        alive_ = false;
    }

private:
    std::shared_ptr<EpisodeState> lock_episode() const {
        auto episode = episode_.lock();
        if (!episode) {
            throw std::runtime_error("episode has expired");
        }
        return episode;
    }

    void check_valid(const EpisodeState& episode) const {
        if (!episode.open) {
            throw std::runtime_error("episode is closed");
        }
        if (!alive_) {
            throw std::runtime_error("actor is destroyed");
        }
    }

    std::weak_ptr<EpisodeState> episode_;
    bool alive_ = true;
    int value_ = 0;
};

class Episode {
public:
    Episode() : state_(std::make_shared<EpisodeState>()) {}

    std::shared_ptr<Actor> actor() {
        std::lock_guard<std::mutex> guard(state_->mutex);
        if (!state_->open) {
            throw std::runtime_error("episode is closed");
        }
        if (!actor_) {
            actor_ = std::make_shared<Actor>(state_);
        }
        return actor_;
    }

    void close() {
        std::shared_ptr<Actor> released;
        {
            std::lock_guard<std::mutex> guard(state_->mutex);
            state_->open = false;
            released = std::move(actor_);
        }
    }

    int destroyed_actors() const {
        return state_->destroyed_actors.load(std::memory_order_relaxed);
    }

private:
    std::shared_ptr<EpisodeState> state_;
    std::shared_ptr<Actor> actor_;
};

struct Measurement {
    explicit Measurement(std::uint64_t number) : sequence(number) {}
    const std::uint64_t sequence;
};

class Sensor {
public:
    explicit Sensor(std::size_t capacity) : capacity_(capacity), entries_(capacity) {
        if (capacity_ == 0) {
            throw std::invalid_argument("capacity must be positive");
        }
        worker_ = std::thread(&Sensor::run, this);
    }

    Sensor(const Sensor&) = delete;
    Sensor& operator=(const Sensor&) = delete;

    ~Sensor() { stop(); }

    void emit(std::uint64_t sequence) {
        std::lock_guard<std::mutex> guard(mutex_);
        if (stopped_) {
            throw std::runtime_error("sensor is stopped");
        }
        if (pending_ + ready_ == capacity_) {
            throw std::runtime_error("sensor queue is full");
        }
        entries_[(head_ + ready_ + pending_) % capacity_] =
            std::make_shared<Measurement>(sequence);
        ++pending_;
        changed_.notify_all();
    }

    bool wait_ready(std::size_t count, int timeout_ms) {
        if (count == 0 || count > capacity_ || timeout_ms < 0) {
            throw std::invalid_argument("invalid wait arguments");
        }
        std::unique_lock<std::mutex> lock(mutex_);
        changed_.wait_for(lock, std::chrono::milliseconds(timeout_ms), [&] {
            return ready_ >= count || stopped_;
        });
        return ready_ >= count;
    }

    std::shared_ptr<Measurement> take() {
        std::lock_guard<std::mutex> guard(mutex_);
        if (ready_ == 0) {
            return nullptr;
        }
        auto measurement = std::move(entries_[head_]);
        head_ = (head_ + 1) % capacity_;
        --ready_;
        return measurement;
    }

    void stop() {
        std::lock_guard<std::mutex> stop_guard(stop_mutex_);
        {
            std::lock_guard<std::mutex> guard(mutex_);
            stopped_ = true;
            for (auto& entry : entries_) {
                entry.reset();
            }
            pending_ = 0;
            ready_ = 0;
            changed_.notify_all();
        }
        if (worker_.joinable()) {
            worker_.join();
        }
    }

private:
    void run() {
        std::unique_lock<std::mutex> lock(mutex_);
        for (;;) {
            changed_.wait(lock, [&] { return stopped_ || pending_ != 0; });
            if (stopped_) {
                return;
            }
            --pending_;
            ++ready_;
            changed_.notify_all();
        }
    }

    const std::size_t capacity_;
    std::mutex stop_mutex_;
    std::mutex mutex_;
    std::condition_variable changed_;
    bool stopped_ = false;
    std::vector<std::shared_ptr<Measurement>> entries_;
    std::size_t head_ = 0;
    std::size_t pending_ = 0;
    std::size_t ready_ = 0;
    std::thread worker_;
};

} // namespace standin
