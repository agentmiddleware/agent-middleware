"""Regression cases for the offline navigation check."""

from check_site_links import check_site_links


def test_redirects_queries_and_external_links(tmp_path):
    (tmp_path / "index.html").write_text(
        '<a href="/quickstart?test=1#first%2Dstep">Guide</a>'
        '<a href="https://www.agentmiddleware.dev/#home" id="home">Home</a>'
        '<a href="/openapi.json">API</a><a href="mailto:test@example.org">Mail</a>'
        '<a href="//example.org/#elsewhere">External</a>'
        '<output for="x y"></output><input id="x"><input id="y">'
    )
    guide = tmp_path / "docs" / "three-minute-quickstart"
    guide.mkdir(parents=True)
    (guide / "index.html").write_text(
        '<h2 id="first-step">Go</h2><a href="../../#home">Back</a>'
    )
    assert check_site_links(tmp_path) == []


def test_broken_references_include_page_and_line(tmp_path):
    (tmp_path / "index.html").write_text(
        '<input id="one"><input id="one">\n'
        '<label for="absent">Label</label>\n'
        '<button aria-describedby="one hint">Go</button>\n'
        '<a href="/proof/?sample=replay#wrong">Inspect</a>\n'
        '<script src="/gone.js?v=1"></script>'
    )
    (tmp_path / "proof").mkdir()
    (tmp_path / "proof" / "index.html").write_text('<h1 id="right">Receipt</h1>')
    assert check_site_links(tmp_path) == [
        "/index.html:1 duplicate id 'one'",
        "/index.html:2 for references missing id 'absent'",
        "/index.html:3 aria-describedby references missing id 'hint'",
        "/index.html:4 missing anchor /proof/index.html#wrong",
        "/index.html:5 missing file /gone.js",
    ]
