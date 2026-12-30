"""JavaScript and CSS libraries that no package file lists: copied into the project, or loaded from a CDN.

Only libraries on the list below, or named by a public npm CDN, are treated as public packages.
Anything else is listed as a local file, so the name of private code is never sent anywhere.
"""
from __future__ import annotations

import re
from typing import Optional

from stackbom.files import Project, UnreadableFile, host_of, join
from stackbom.models import Component, Result, ScanInput, Source

VENDOR_FOLDERS = {"vendor", "vendors", "vendored", "third_party", "third-party", "thirdparty", "3rdparty"}
MIXED_FOLDERS = {"lib", "libs", "external", "plugins"}  # often hold your own code too, so more proof is needed
PAGES = (".html", ".htm", ".jinja", ".jinja2", ".j2", ".ejs", ".hbs", ".php", ".cshtml", ".twig", ".erb")
VERSION = r"\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z][0-9A-Za-z.]*)?"
EXACT = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?")

# Name as used in files, comments and on cdnjs (lower case, without ".js") -> name on npm.
KNOWN = {name: name for name in (
    "jquery jquery-ui bootstrap react react-dom vue angular lodash underscore backbone moment moment-timezone d3 axios marked html2canvas "
    "jspdf dompurify handlebars mustache knockout three select2 sweetalert2 toastr leaflet echarts apexcharts mermaid katex mathjax tinymce "
    "quill codemirror alpinejs tailwindcss xlsx papaparse jszip pdfmake gsap swiper flatpickr fullcalendar cropperjs sortablejs clipboard "
    "showdown markdown-it crypto-js bulma requirejs core-js dayjs luxon xterm cytoscape vis-network font-awesome ember-source preact "
    "redux jquery-migrate jquery-validation socket.io-client video.js highlight.js prismjs chart.js html2pdf.js plotly.js").split()}
KNOWN |= {
    "vuejs": "vue", "angularjs": "angular", "html2pdf": "html2pdf.js", "chart": "chart.js", "chartjs": "chart.js", "highlight": "highlight.js",
    "prism": "prismjs", "purify": "dompurify", "socket.io": "socket.io-client", "video": "video.js", "plotly": "plotly.js",
    "datatables": "datatables.net", "jquery.datatables": "datatables.net", "jquery.validate": "jquery-validation", "jqueryui": "jquery-ui",
    "jquery ui": "jquery-ui", "htmx": "htmx.org", "alpine": "alpinejs", "ace": "ace-builds", "pdf": "pdfjs-dist", "hammer": "hammerjs",
    "slick": "slick-carousel", "cropper": "cropperjs", "sortable": "sortablejs", "forge": "node-forge", "normalize": "normalize.css",
    "animate": "animate.css", "require": "requirejs", "babel": "@babel/standalone", "popper": "@popperjs/core", "popper.js": "@popperjs/core",
    "fontawesome": "@fortawesome/fontawesome-free", "font awesome free": "@fortawesome/fontawesome-free", "font awesome": "font-awesome",
    "lodash.js": "lodash", "sweetalert": "sweetalert", "crypto": "crypto-js", "ember": "ember-source"}


class WebParser:
    ecosystem = "npm"
    label = "JavaScript"

    def __init__(self, project: Project):
        self.project = project

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        parts = {part.lower() for part in folder.split("/")}
        for name in sorted(files):
            lower = name.lower()
            if lower.endswith((".js", ".mjs", ".cjs", ".css")):
                self._library(result, join(folder, name), lower, bool(parts & VENDOR_FOLDERS), bool(parts & MIXED_FOLDERS))
            elif lower.endswith(PAGES):
                self._page(result, join(folder, name))
        return result

    # -- files copied into the project ------------------------------------------

    def _library(self, result: Result, path: str, lower: str, in_vendor: bool, in_mixed: bool) -> None:
        stem, file_version = _file_name(lower)
        minified = ".min." in lower
        by_file = KNOWN.get(stem) if in_vendor or minified or file_version else None
        try:
            head = self.project.head(path, 4096)
        except UnreadableFile as error:
            if by_file or in_vendor:
                result.warn(path, str(error))
            return
        title, comment_version = _comment(head)
        package = by_file or KNOWN.get(title)
        script = not lower.endswith(".css")
        if package is None:
            # Your own code is not reported. A script in a vendor folder, or minified with a name and version, is someone else's.
            if not script or not (in_vendor and comment_version or minified and (in_vendor or in_mixed or comment_version)):
                return
        try:
            text = self.project.text(path) if script else head
        except UnreadableFile as error:
            result.warn(path, str(error))
            text = head
        inside = sorted(set(re.findall(r"[\"'](?:\./|\.\./)*node_modules/((?:@[\w.-]+/)?[\w.-]+)/", text)) - {package})
        version = file_version or comment_version
        if package and not version and not inside:
            stated = set(re.findall(r"(?:\bVERSION|\breconcilerVersion)\s*[=:]\s*[\"'](\d+\.\d+\.\d+)[\"']", text, re.I))
            version = stated.pop() if len(stated) == 1 else None
        _add(result, package or stem, version, "registry" if package else "path", Source(path, 1))
        result.inputs.add(ScanInput(path, "npm", "copied library", False))
        if inside:
            shown = ", ".join(inside[:12]) + (f" and {len(inside) - 12} more" if len(inside) > 12 else "")
            result.warn(path, f"This file also contains other packages whose versions are not stated, so they are not listed: {shown}.")

    # -- pages that load libraries from elsewhere ---------------------------------

    def _page(self, result: Result, path: str) -> None:
        try:
            text = self.project.text(path)
        except UnreadableFile as error:
            result.warn(path, str(error))
            return
        text = re.sub(r"<!--.*?-->", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
        for tag in re.finditer(r"<(script|link)\b[^>]*>", text, re.I):
            address = re.search(r"\b(?:src|href)\s*=\s*[\"']?((?:https?:)?//[^\"'\s>]+)", tag[0], re.I)
            if not address or tag[1].lower() == "link" and not re.search(r"\brel\s*=\s*[\"']?[^\"'>]*(stylesheet|preload)", tag[0], re.I):
                continue
            url = address[1] if address[1].startswith("http") else "https:" + address[1]
            found = from_cdn(url)
            line = text.count("\n", 0, tag.start()) + 1
            if found:
                _add(result, *found, Source(path, line))
                result.inputs.add(ScanInput(path, "npm", "web page", False))
            elif tag[1].lower() == "script":
                result.warn(path, f"Loads a script from {host_of(url) or 'another site'} that could not be identified, so it is not listed.")


def from_cdn(url: str) -> Optional[tuple[str, Optional[str], str]]:
    """(package, version or range, origin) for the addresses of well-known CDNs."""
    host = host_of(url)
    path = re.sub(r"[?#].*", "", url.split("//", 1)[1].partition("/")[2])
    if host in ("cdn.jsdelivr.net", "unpkg.com", "esm.sh", "cdn.skypack.dev", "esm.run"):
        if host == "cdn.jsdelivr.net":
            if not path.startswith("npm/"):
                return None
            path = path[4:]
        match = re.match(r"((?:@[\w.-]+/)?[\w.-]+)(?:@([^/]+))?", path)
        return (match[1], match[2], "registry") if match else None
    if host in ("cdnjs.cloudflare.com", "ajax.googleapis.com"):
        match = re.match(r"ajax/libs/([^/]+)/([^/]+)/", path)
        if not match:
            return None
        package = KNOWN.get(re.sub(r"\.js$", "", match[1].lower())) or KNOWN.get(match[1].lower())
        return (package, match[2], "registry") if package else (match[1], match[2], "url")
    if host == "code.jquery.com":
        match = re.match(rf"(?:ui/({VERSION})/|(jquery(?:-migrate)?)-({VERSION}))", path)
        return (("jquery-ui", match[1], "registry") if match[1] else (match[2], match[3], "registry")) if match else None
    if host.endswith("bootstrapcdn.com"):
        match = re.match(rf"(bootstrap|font-awesome)/({VERSION})/", path)
        return (match[1], match[2], "registry") if match else None
    return ("tailwindcss", None, "registry") if host == "cdn.tailwindcss.com" else None


def _add(result: Result, name: str, version: Optional[str], origin: str, source: Source) -> None:
    if name == "@popperjs/core" and (version or "").startswith("1."):
        name = "popper.js"  # renamed for version 2
    if name == "font-awesome" and version and not version.startswith("4."):
        name = "@fortawesome/fontawesome-free"
    exact = version if version and EXACT.fullmatch(version) else None
    known_range = version and re.match(r"[\^~]?\d", version)
    result.add(Component("npm", name, exact, direct=True, scope="runtime", origin=origin, sources={source},
                         confidence="medium" if exact else "low" if known_range else "unknown", specs={version} if version and not exact else set()))


def _file_name(lower: str) -> tuple[str, Optional[str]]:
    """"jquery-3.7.1.slim.min.js" -> ("jquery", "3.7.1")"""
    stem = re.sub(r"\.(js|mjs|cjs|css)$", "", lower)
    ending = r"[.-](min|bundle|umd|esm|slim|full|all|global|runtime|prod|production|development|dev|legacy|core|iife|cjs|browser|pkgd|standalone)$"
    version = None
    while True:
        shorter = re.sub(ending, "", stem)
        match = re.search(rf"[.@_-]v?({VERSION})$", shorter)
        if match and version is None:
            version, shorter = match[1], shorter[:match.start()]
        if shorter == stem or not shorter:
            return stem, version
        stem = shorter


def _comment(head: str) -> tuple[str, Optional[str]]:
    """The name and version a file states in its first comment, such as "/*! jQuery v3.7.1 | ..."."""
    match = re.match(r"\s*(?:[\"']use strict[\"'];?\s*)?(/\*.*?(?:\*/|$)|(?://[^\n]*\n?\s*)+)", head, re.S)
    if not match:
        return "", None
    lines = [re.sub(r"^[\s/*!]+|@(license|preserve|name)\b", "", line).strip() for line in match[1].splitlines()[:12]]
    for line in filter(None, lines):
        named = re.match(rf"([A-Za-z][\w. -]{{0,40}}?)(?:\s+JavaScript Library)?[\s,:|-]+(?:version|release)?[\s:]*v?({VERSION})(?![\w.])", line, re.I)
        if named and named[1].lower() not in ("version", "copyright", "requires", "date", "build", "v"):
            name = named[1].strip().lower()
            return (name if name in KNOWN else re.sub(r"\.?js$", "", name)), named[2]
        alone = re.match(rf"(?:@?version|v)[\s:]*v?({VERSION})(?![\w.])", line, re.I)
        if alone:
            return "", alone[1]
        if re.match(r"(requires|depends|includes)\b", line, re.I):
            break
    return "", None
