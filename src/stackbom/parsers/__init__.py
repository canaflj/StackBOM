from stackbom.parsers.dart import DartParser
from stackbom.parsers.docker import DockerParser
from stackbom.parsers.gradle import GradleParser
from stackbom.parsers.npm import NpmParser
from stackbom.parsers.python import PythonParser
from stackbom.parsers.scripts import InstallScripts
from stackbom.parsers.web import WebParser

PARSERS = (PythonParser, NpmParser, WebParser, DartParser, GradleParser, DockerParser, InstallScripts)
