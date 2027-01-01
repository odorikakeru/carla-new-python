#include <nanobind/nanobind.h>
#include <nanobind/stl/optional.h>
#include <nanobind/stl/string.h>

#include <exception>
#include <mutex>
#include <thread>

#include "frame_source.hpp"

namespace nb = nanobind;

namespace {

void direct_callback_probe(std::size_t count, const nb::callable& callback) {
    std::exception_ptr failure;
    std::thread producer([&] {
        try {
            for (std::size_t index = 0; index < count; ++index) {
                nb::gil_scoped_acquire acquire;
                callback(index);
            }
        } catch (...) {
            failure = std::current_exception();
        }
    });

    {
        nb::gil_scoped_release release;
        producer.join();
    }
    if (failure) {
        std::rethrow_exception(failure);
    }
}

} // namespace

NB_MODULE(carla_native_ingress, module) {
    nb::class_<ingress::FrameRecord>(module, "FrameRecord")
        .def_ro("frame_id", &ingress::FrameRecord::frame_id)
        .def_ro("timestamp", &ingress::FrameRecord::timestamp);

    nb::class_<ingress::SourceDiagnostics>(module, "SourceDiagnostics")
        .def_ro("capacity", &ingress::SourceDiagnostics::capacity)
        .def_ro("queue_depth", &ingress::SourceDiagnostics::queue_depth)
        .def_ro("accepted", &ingress::SourceDiagnostics::accepted)
        .def_ro("transferred", &ingress::SourceDiagnostics::transferred)
        .def_ro("rejected", &ingress::SourceDiagnostics::rejected)
        .def_ro("active_producers", &ingress::SourceDiagnostics::active_producers)
        .def_ro("waiting_admissions", &ingress::SourceDiagnostics::waiting_admissions)
        .def_ro(
            "peak_waiting_admissions",
            &ingress::SourceDiagnostics::peak_waiting_admissions
        )
        .def_ro("state", &ingress::SourceDiagnostics::state);

    nb::class_<ingress::SyntheticFrameSource>(module, "SyntheticFrameSource")
        .def(
            nb::init<std::size_t, std::size_t, std::size_t, int>(),
            nb::arg("capacity"),
            nb::arg("producer_count") = 1,
            nb::arg("frames_per_producer") = 1,
            nb::arg("startup_failure_after") = -1
        )
        .def(
            "start",
            &ingress::SyntheticFrameSource::start,
            nb::call_guard<nb::gil_scoped_release>()
        )
        .def(
            "take",
            &ingress::SyntheticFrameSource::take,
            nb::call_guard<nb::gil_scoped_release>()
        )
        .def(
            "wait_for_blocked_admission",
            &ingress::SyntheticFrameSource::wait_for_blocked_admission,
            nb::call_guard<nb::gil_scoped_release>()
        )
        .def(
            "wait_for_quiescence",
            &ingress::SyntheticFrameSource::wait_for_quiescence,
            nb::call_guard<nb::gil_scoped_release>()
        )
        .def(
            "stop",
            &ingress::SyntheticFrameSource::stop,
            nb::call_guard<nb::gil_scoped_release>()
        )
        .def("diagnostics", &ingress::SyntheticFrameSource::diagnostics);

    module.def(
        "direct_callback_probe",
        &direct_callback_probe,
        nb::arg("count"),
        nb::arg("callback")
    );
}
