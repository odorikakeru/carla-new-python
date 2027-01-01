cmake_minimum_required(VERSION 3.15)
project(native_ingress_experiment LANGUAGES CXX)

find_package(Python 3.15 REQUIRED COMPONENTS Interpreter Development.Module)
find_package(nanobind CONFIG REQUIRED)
find_package(Threads REQUIRED)

nanobind_add_module(carla_native_ingress FREE_THREADED binding.cpp)
target_compile_features(carla_native_ingress PRIVATE cxx_std_20)
target_link_libraries(carla_native_ingress PRIVATE Threads::Threads)
set_target_properties(carla_native_ingress PROPERTIES
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}"
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}"
    LIBRARY_OUTPUT_DIRECTORY_RELEASE "${CMAKE_BINARY_DIR}"
    RUNTIME_OUTPUT_DIRECTORY_RELEASE "${CMAKE_BINARY_DIR}"
)
