#include <nanobind/nanobind.h>
#include <nanobind/stl/shared_ptr.h>

#include "standin.hpp"

namespace nb = nanobind;

NB_MODULE(libcarla_standin, module) {
    nb::class_<standin::Actor>(module, "Actor")
        .def("increment", &standin::Actor::increment)
        .def("value", &standin::Actor::value)
        .def("destroy", &standin::Actor::destroy);

    nb::class_<standin::Episode>(module, "Episode")
        .def(nb::init<>())
        .def("actor", &standin::Episode::actor)
        .def("close", &standin::Episode::close)
        .def("destroyed_actors", &standin::Episode::destroyed_actors);

    nb::class_<standin::Measurement>(module, "Measurement")
        .def_ro("sequence", &standin::Measurement::sequence);

    nb::class_<standin::Sensor>(module, "Sensor")
        .def(nb::init<std::size_t>())
        .def("emit", &standin::Sensor::emit)
        .def("wait_ready", &standin::Sensor::wait_ready,
             nb::call_guard<nb::gil_scoped_release>())
        .def("take", &standin::Sensor::take)
        .def("stop", &standin::Sensor::stop,
             nb::call_guard<nb::gil_scoped_release>());
}
