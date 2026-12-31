#pragma once

#include <atomic>
#include <chrono>
#include <functional>
#include <stdexcept>
#include <thread>

class NativeObject {
public:
    explicit NativeObject(int value) : value_(value) {}

    ~NativeObject() { destroyed_.fetch_add(1, std::memory_order_relaxed); }

    int value() const { return value_.load(std::memory_order_relaxed); }

    void set_value(int value) { value_.store(value, std::memory_order_relaxed); }

    static void reset_destroyed() { destroyed_.store(0, std::memory_order_relaxed); }

    static int destroyed() { return destroyed_.load(std::memory_order_relaxed); }

private:
    std::atomic<int> value_;
    inline static std::atomic<int> destroyed_{0};
};

inline int invoke_callback(const std::function<int(int)>& callback, int value) {
    return callback(value);
}

inline void raise_native_error() {
    throw std::runtime_error("synthetic native failure");
}

inline std::atomic<int> active_calls{0};
inline std::atomic<int> maximum_active_calls{0};

inline void reset_call_counts() {
    active_calls.store(0, std::memory_order_relaxed);
    maximum_active_calls.store(0, std::memory_order_relaxed);
}

inline int overlap_probe(int milliseconds) {
    const int active = active_calls.fetch_add(1, std::memory_order_relaxed) + 1;
    int observed = maximum_active_calls.load(std::memory_order_relaxed);
    while (observed < active &&
           !maximum_active_calls.compare_exchange_weak(
               observed, active, std::memory_order_relaxed)) {
    }

    std::this_thread::sleep_for(std::chrono::milliseconds(milliseconds));
    active_calls.fetch_sub(1, std::memory_order_relaxed);
    return maximum_active_calls.load(std::memory_order_relaxed);
}
