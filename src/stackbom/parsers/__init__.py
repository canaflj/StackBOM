from stackbom.parsers.cpp import CppParser
from stackbom.parsers.dart import DartParser
from stackbom.parsers.docker import DockerParser
from stackbom.parsers.dotnet import DotnetParser
from stackbom.parsers.elixir import ElixirParser
from stackbom.parsers.go import GoParser
from stackbom.parsers.gradle import GradleParser
from stackbom.parsers.maven import MavenParser
from stackbom.parsers.npm import NpmParser
from stackbom.parsers.others import OtherTypes
from stackbom.parsers.php import PhpParser
from stackbom.parsers.programs import ProgramParser
from stackbom.parsers.python import PythonParser
from stackbom.parsers.ruby import RubyParser
from stackbom.parsers.rust import RustParser
from stackbom.parsers.scripts import InstallScripts
from stackbom.parsers.swift import SwiftParser
from stackbom.parsers.web import WebParser

PARSERS = (PythonParser, NpmParser, WebParser, DartParser, GradleParser, MavenParser, DotnetParser, GoParser, RustParser, PhpParser, RubyParser,
           ElixirParser, SwiftParser, CppParser, ProgramParser, DockerParser, InstallScripts, OtherTypes)
