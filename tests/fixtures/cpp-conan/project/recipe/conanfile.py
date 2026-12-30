from conan import ConanFile


class Tool(ConanFile):
    name = "tool"
    version = "1.0"
    requires = "boost/1.81.0", "zlib/1.2.13"
    # requires = "gone/1.0"

    def requirements(self):
        self.requires("spdlog/1.11.0")

    def build_requirements(self):
        self.tool_requires("ninja/1.11.1")
        self.test_requires("catch2/3.3.2")
