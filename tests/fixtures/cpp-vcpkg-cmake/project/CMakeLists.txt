cmake_minimum_required(VERSION 3.20)
project(viewer)
include(FetchContent)

# FetchContent_Declare(gone GIT_REPOSITORY https://github.com/a/gone.git GIT_TAG v1.0.0)
FetchContent_Declare(
  json
  GIT_REPOSITORY https://github.com/nlohmann/json.git
  GIT_TAG        v3.11.2 # pinned
)
FetchContent_Declare(googletest URL https://github.com/google/googletest/archive/refs/tags/v1.13.0.zip)
FetchContent_Declare(imgui GIT_REPOSITORY https://github.com/ocornut/imgui.git GIT_TAG master)
FetchContent_Declare(${EXTRA} GIT_REPOSITORY https://github.com/a/b.git)
CPMAddPackage("gh:gabime/spdlog@1.11.0")
CPMAddPackage(NAME cxxopts GITHUB_REPOSITORY jarro2783/cxxopts VERSION 3.1.1)

find_package(Threads REQUIRED)
find_package(OpenSSL REQUIRED)
find_package(Qt6 COMPONENTS Widgets)
