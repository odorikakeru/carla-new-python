cmake_minimum_required(VERSION 3.15)
project(libcarla_standin LANGUAGES CXX)

find_package(Python 3.15 REQUIRED COMPONENTS Interpreter Development.Module)
find_package(nanobind CONFIG REQUIRED)
find_package(Threads REQUIRED)

nanobind_add_module(libcarla_standin FREE_THREADED binding.cpp)
target_compile_features(libcarla_standin PRIVATE cxx_std_17)
target_link_libraries(libcarla_standin PRIVATE Threads::Threads)
set_target_properties(libcarla_standin PROPERTIES
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}"
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}"
    LIBRARY_OUTPUT_DIRECTORY_RELEASE "${CMAKE_BINARY_DIR}"
    RUNTIME_OUTPUT_DIRECTORY_RELEASE "${CMAKE_BINARY_DIR}"
)
