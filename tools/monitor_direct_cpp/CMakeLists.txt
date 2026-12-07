cmake_minimum_required(VERSION 3.20)
project(monitor_direct_cpp LANGUAGES C CXX)

find_package(Ceres 2.2 REQUIRED)
set(PYBIND11_FINDPYTHON ON)
find_package(Python COMPONENTS Interpreter Development.Module REQUIRED)
find_package(pybind11 CONFIG REQUIRED)

pybind11_add_module(_monitor_direct_cpp native_backend.cpp)
target_compile_features(_monitor_direct_cpp PRIVATE cxx_std_17)
target_compile_options(_monitor_direct_cpp PRIVATE -O3 -Wall -Wextra -Wpedantic)
target_link_libraries(_monitor_direct_cpp PRIVATE Ceres::ceres)
