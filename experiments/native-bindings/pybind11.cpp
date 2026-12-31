#include <pybind11/functional.h>
#include <pybind11/pybind11.h>

#include "native_api.hpp"

namespace py = pybind11;

PYBIND11_MODULE(pybind11_poc, module, py::mod_gil_not_used()) {
    py::class_<NativeObject>(module, "NativeObject")
        .def("value", &NativeObject::value)
        .def("set_value", &NativeObject::set_value);

    module.def("make_object",
               [](int value) { return new NativeObject(value); },
               py::return_value_policy::take_ownership);
    module.def("reset_destroyed", &NativeObject::reset_destroyed);
    module.def("destroyed", &NativeObject::destroyed);
    module.def("invoke_callback", &invoke_callback);
    module.def("raise_native_error", &raise_native_error);
    module.def("reset_call_counts", &reset_call_counts);
    module.def("overlap_probe",
               &overlap_probe,
               py::call_guard<py::gil_scoped_release>());
}
