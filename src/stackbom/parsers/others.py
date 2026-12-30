"""What StackBOM cannot list: package types it does not read yet, and code without a file that names its packages.
Both are reported, so that the list is not taken for complete."""
from __future__ import annotations

import re
from fnmatch import fnmatch

from stackbom.files import join
from stackbom.models import Result
from stackbom.parsers.base import Reader

FILES = {
    "cartfile": "iOS (Carthage)", "rebar.config": "Erlang", "build.sbt": "Scala (sbt)", "ivy.xml": "Java (Ivy)",
    "paket.dependencies": ".NET (Paket)", "project.clj": "Clojure", "deps.edn": "Clojure", "stack.yaml": "Haskell", "cpanfile": "Perl", "renv.lock": "R",
    "module.bazel": "Bazel",
}
# Language: endings of its code, files that name its packages, and how the message calls those. JavaScript is not here: nearly every web page
# has some, and copied libraries are recognised by web.py.
LANGUAGES = {
    "PHP": ((".php",), ("composer.json", "composer.lock"), "composer.json"),
    "Python": ((".py",), ("*requirements*.txt", "*requirements*.in", "pyproject.toml", "setup.py", "setup.cfg", "pipfile", "pipfile.lock", "uv.lock", "poetry.lock", "pdm.lock",
                          "pylock*.toml", "environment.yml", "environment.yaml", "conda-lock.yml"), "requirements.txt or pyproject.toml"),
    "Ruby": ((".rb",), ("gemfile", "gemfile.lock", "gems.rb", "gems.locked", "*.gemspec"), "Gemfile"),
    "Go": ((".go",), ("go.mod",), "go.mod"),
    "Rust": ((".rs",), ("cargo.toml", "cargo.lock"), "Cargo.toml"),
    "Java or Kotlin": ((".java", ".kt"), ("pom.xml", "*.gradle", "*.gradle.kts", "*.lockfile", "ivy.xml", "build.sbt", "module.bazel"), "pom.xml or build.gradle"),
    ".NET": ((".cs", ".vb", ".fs"), ("*.csproj", "*.vbproj", "*.fsproj", "packages.config", "packages.lock.json", "paket.dependencies"), "project file (such as .csproj)"),
    "Dart": ((".dart",), ("pubspec.yaml", "pubspec.lock"), "pubspec.yaml"),
    "Elixir": ((".ex",), ("mix.exs", "mix.lock"), "mix.exs"),
    "Swift": ((".swift",), ("package.swift", "package.resolved", "podfile", "cartfile", "project.pbxproj"), "Package.swift or Xcode project"),
    "C or C++": ((".c", ".cc", ".cpp", ".cxx", ".h", ".hpp"), ("conanfile.txt", "conanfile.py", "conan.lock", "vcpkg.json", "cmakelists.txt"), "conanfile, vcpkg.json or CMakeLists.txt"),
}
NOT_READ = {"Scala": (".scala",), "Haskell": (".hs",), "Perl": (".pl", ".pm"), "Lua": (".lua",), "R": (".r",), "Erlang": (".erl",), "Visual Basic 6": (".bas", ".vbp"), "Pascal or Delphi": (".pas",)}
PLATFORMS = {"ios", "macos", "linux", "windows", "android"}  # Flutter and React Native make these folders, with code of their own in them
A_FEW = 5  # fewer code files than this, next to packages of another type, are usually helper scripts


class OtherTypes(Reader):
    label = "Other"
    started = False

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        if not self.started:
            self.started = True
            self._code_without_packages(result)
        for name in files:
            kind = FILES.get(name.lower()) or ("Haskell" if name.lower().endswith(".cabal") else None)
            if kind:
                result.warn(join(folder, name), f"{kind} packages are not supported yet, so they are not in the list.")
            elif name == ".gitmodules":
                text = self.read(result, self.project.text, join(folder, name)) or ""
                names = sorted(set(re.findall(r"(?m)^\s*path\s*=\s*(\S.*?)\s*$", text)))
                if names:
                    shown = ", ".join(names[:10]) + (", ..." if len(names) > 10 else "")
                    result.warn(join(folder, name), f"Uses code from other Git repositories: {shown}. Which versions those are is not in a file, so they are not listed here.")
        return result

    def _code_without_packages(self, result: Result) -> None:
        apps = [folder for folder, files in self.project.folders.items() if files & {"pubspec.yaml", "package.json"}]
        made = tuple(f"{app}/{platform}/" if app else f"{platform}/" for app in apps for platform in PLATFORMS)
        names = [name.lower() for folder, files in self.project.folders.items() if not f"{folder}/".lower().startswith(tuple(m.lower() for m in made)) for name in files]
        listed = {language: any(fnmatch(name, pattern) for name in set(names) for pattern in patterns) for language, (_, patterns, _) in LANGUAGES.items()}
        listed["Python"] = listed["Python"] or bool(self.project.venvs)
        nothing = not any(listed.values()) and "package.json" not in names
        for language, (endings, _, wanted) in LANGUAGES.items():
            found = sum(name.endswith(endings) for name in names)
            if not listed[language] and (found >= A_FEW or found and nothing):
                result.warn(".", f"{language} code was found ({found} {'file' if found == 1 else 'files'}), but no {wanted}. So it is not known which packages it uses, "
                                 "and libraries that were copied into the project by hand are not listed.")
        for language, endings in NOT_READ.items():
            found = sum(name.endswith(endings) for name in names)
            if found >= A_FEW or found and nothing:
                result.warn(".", f"{language} code was found ({found} {'file' if found == 1 else 'files'}), but StackBOM does not support {language} yet. So its packages are not in the list.")
