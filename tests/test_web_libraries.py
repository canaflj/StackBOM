"""Libraries without a package file: copied in, loaded from a CDN, or installed by a script."""
import httpx
import pytest

from stackbom.lookups import Lookups
from stackbom.parsers.web import from_cdn
from stackbom.store import Store
from test_safety import write


def found(result):
    return {(c.name, c.version, c.origin, c.confidence) for c in result.components.values()}


@pytest.mark.parametrize("path, content, expected", [
    ("vendor/jquery.js", "/*! jQuery v3.7.1 | (c) OpenJS Foundation */", ("jquery", "3.7.1", "registry", "medium")),
    ("js/jquery-3.6.0.slim.min.js", "x", ("jquery", "3.6.0", "registry", "medium")),
    ("js/jquery-3.6.0.min.js", "/*! jQuery v3.5.0 */", ("jquery", "3.6.0", "registry", "medium")),
    ("css/bootstrap.min.css", "@charset \"UTF-8\";/*!\n * Bootstrap v5.3.2 (https://getbootstrap.com/)\n */", ("bootstrap", None, "registry", "unknown")),
    ("css/bootstrap.css", "/*!\n * Bootstrap  v5.3.2 (https://getbootstrap.com/)\n */", ("bootstrap", "5.3.2", "registry", "medium")),
    ("js/any-name.js", "/**\n * marked v12.0.2 - a markdown parser\n */", ("marked", "12.0.2", "registry", "medium")),
    ("vendor/react-dom.js", '/** @license React\n * react-dom.production.min.js */\nx={reconcilerVersion:"18.3.1"};y.version="18.3.1-next-1"', ("react-dom", "18.3.1", "registry", "medium")),
    ("vendor/vue.js", 'var a={VERSION:"1.0.0"},b={VERSION:"2.0.0"}', ("vue", None, "registry", "unknown")),
    ("lib/chart.min.js", "x", ("chart.js", None, "registry", "unknown")),
    ("vendor/company-secret-widget.min.js", "x", ("company-secret-widget", None, "path", "unknown")),
    ("lib/company-tool-2.1.0.min.js", "x", ("company-tool", "2.1.0", "path", "medium")),
])
def test_copied_library(tmp_path, scan, path, content, expected):
    write(tmp_path, {path: content})
    assert found(scan(tmp_path)) == {expected}


def test_your_own_code_is_not_reported(tmp_path, scan):
    write(tmp_path, {"src/app.js": "/* App v1.0.0 */ run()", "lib/chart.js": "export const chart = 1", "src/react.js": "import x from 'y'",
                     "vendor/readme.js": "// notes", "js/app.min.js": "run()", "vendor/site.min.css": "a{}"})
    assert found(scan(tmp_path)) == set()


def test_packages_inside_a_bundle_are_mentioned(tmp_path, scan):
    write(tmp_path, {"vendor/html2pdf.bundle.min.js": '"./node_modules/dompurify/a.js";"./node_modules/@babel/runtime/b.js";VERSION="9.9.9"'})
    result = scan(tmp_path)
    assert found(result) == {("html2pdf.js", None, "registry", "unknown")}  # 9.9.9 may belong to something inside
    assert [w.message for w in result.warnings] == [
        "This file also contains other packages whose versions are not stated, so they are not listed: @babel/runtime, dompurify."]


@pytest.mark.parametrize("url, expected", [
    ("https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.js", ("chart.js", "4.4.0", "registry")),
    ("https://cdn.jsdelivr.net/npm/@popperjs/core@2/x.js", ("@popperjs/core", "2", "registry")),
    ("https://cdn.jsdelivr.net/gh/someone/repo@1.0.0/x.js", None),
    ("https://unpkg.com/vue", ("vue", None, "registry")),
    ("https://cdnjs.cloudflare.com/ajax/libs/html2pdf.js/0.10.1/html2pdf.bundle.min.js", ("html2pdf.js", "0.10.1", "registry")),
    ("https://cdnjs.cloudflare.com/ajax/libs/rare-thing/1.2.3/x.js", ("rare-thing", "1.2.3", "url")),
    ("https://ajax.googleapis.com/ajax/libs/jquery/3.5.1/jquery.min.js", ("jquery", "3.5.1", "registry")),
    ("https://code.jquery.com/ui/1.13.2/jquery-ui.js", ("jquery-ui", "1.13.2", "registry")),
    ("https://code.jquery.com/jquery-3.7.1.min.js", ("jquery", "3.7.1", "registry")),
    ("https://maxcdn.bootstrapcdn.com/bootstrap/3.4.1/js/bootstrap.min.js", ("bootstrap", "3.4.1", "registry")),
    ("https://cdn.jsdelivr.net.evil.example/npm/vue@3.0.0", None),
    ("https://example.com/", None),
])
def test_cdn_addresses(url, expected):
    assert from_cdn(url) == expected


def test_pages(tmp_path, scan):
    write(tmp_path, {"index.html": "<!--\n<script src='https://unpkg.com/old@1.0.0'></script>\n-->\n"
                                   "<script src='//unpkg.com/vue@3.4.0/x.js?token=s3cret'></script>\n<script src='/local.js'></script>\n"
                                   "<link rel=canonical href='https://unpkg.com/not-a-library@1.0.0'>\n"
                                   "<link href='https://cdn.jsdelivr.net/npm/bootstrap@^5.1/x.css' rel='stylesheet'>\n"
                                   "<script src='https://u:s3cret@stats.example.com/x.js?k=s3cret'></script>"})
    result = scan(tmp_path)
    assert found(result) == {("vue", "3.4.0", "registry", "medium"), ("bootstrap", None, "registry", "low")}
    assert {s.line for c in result.components.values() if c.name == "vue" for s in c.sources} == {4}
    assert [w.message for w in result.warnings] == ["Loads a script from stats.example.com that could not be identified, so it is not listed."]
    assert "s3cret" not in repr(result)


def test_unknown_libraries_are_never_sent(tmp_path, scan):
    write(tmp_path, {"vendor/company-secret-widget-1.0.0.min.js": "x", "vendor/jquery-3.7.1.min.js": "x",
                     "a.html": "<script src='https://cdnjs.cloudflare.com/ajax/libs/company-rare/1.0.0/x.js'></script>"})
    sent = []

    def internet(request):
        sent.append(str(request.url) + request.content.decode())
        return httpx.Response(200, json={"results": [{}]} if "querybatch" in str(request.url) else {})
    result = scan(tmp_path / "vendor")
    result.merge(scan(tmp_path))
    facts = Lookups(Store(tmp_path / "data"), httpx.Client(transport=httpx.MockTransport(internet)), retry_wait=0).run(result)
    assert any("jquery" in s for s in sent) and not any("company" in s for s in sent)
    assert {k[1]: f.reason for k, f in facts.items() if k[1].startswith("company")} == {
        "company-secret-widget": "Local file", "company-rare": "Comes from a web address"}


@pytest.mark.parametrize("line, tools", [
    ("pip install ansible", "pip"), ("python3 -m pip install 'web>=1' other", "pip"), ("sudo apt-get install -y nginx", "system packages"),
    ("npm install -g pm2", "npm"), ("yarn global add serve", "yarn"), ("Install-Module -Name Pester", "PowerShell modules"),
    ("ansible-galaxy collection install x.y", "ansible-galaxy"), ("RUN pip install a && apt-get install b", "pip, system packages"),
    ("pip install -r requirements.txt", None), ("pip install -e .", None), ("pip install --upgrade pip setuptools", None), ("npm install", None),
    ("npm install --omit=dev", None), ("# pip install web", None), ("echo pip install web", None), ("npm run install-things", None),
])
def test_install_scripts(tmp_path, scan, line, tools):
    write(tmp_path, {"setup.sh": f"#!/bin/sh\n{line}\n"})
    result = scan(tmp_path)
    assert not result.components
    assert [w.message for w in result.warnings] == ([f"This script installs packages that are not in the list ({tools}). See line 2."] if tools else [])


def test_install_scripts_do_not_repeat_what_they_contain(tmp_path, scan):
    write(tmp_path, {"Dockerfile": "RUN pip install --index-url https://u:s3cret@example.com/simple private-thing\n", "x.PS1": "pip install web\n"})
    result = scan(tmp_path)
    assert len(result.warnings) == 2 and "s3cret" not in repr(result) and "private-thing" not in repr(result)
