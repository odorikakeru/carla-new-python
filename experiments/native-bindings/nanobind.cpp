#include <nanobind/nanobind.h>
#include <nanobind/stl/function.h>

#include "native_api.hpp"

namespace nb = nanobind;

NB_MODULE(nanobind_poc, module) {
    nb::class_<NativeObject>(module, "NativeObject")
        .def("value", &NativeObject::value)
        .def("set_value", &NativeObject::set_value);

    module.def("make_object",
               [](int value) { return new NativeObject(value); },
               nb::rv_policy::take_ownership);
    module.def("reset_destroyed", &NativeObject::reset_destroyed);
    module.def("destroyed", &NativeObject::destroyed);
    module.def("invoke_callback", &invoke_callback);
    module.def("raise_native_error", &raise_native_error);
    module.def("reset_call_counts", &reset_call_counts);
    module.def("overlap_probe",
               &overlap_probe,
               nb::call_guard<nb::gil_scoped_release>());
}
