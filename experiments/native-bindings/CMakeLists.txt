cmake_minimum_required(VERSION 3.15)
project(native_binding_experiments LANGUAGES CXX)

find_package(Python 3.15 REQUIRED COMPONENTS Interpreter Development.Module)
find_package(nanobind CONFIG REQUIRED)
find_package(pybind11 CONFIG REQUIRED)

nanobind_add_module(nanobind_poc FREE_THREADED nanobind.cpp)
pybind11_add_module(pybind11_poc pybind11.cpp)

foreach(target nanobind_poc pybind11_poc)
    target_compile_features(${target} PRIVATE cxx_std_17)
    target_include_directories(${target} PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})
    set_target_properties(${target} PROPERTIES
        LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}"
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}"
    )
endforeach()
