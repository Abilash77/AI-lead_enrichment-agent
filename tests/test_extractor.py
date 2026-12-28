from app.extractor import extract, unique_lines
from app.utils import canonical, internal


def test_clean_content_and_extract_contacts():
    page = extract("""
    <title> Example </title><meta name="description" content=" Company site ">
    <nav>Navigation junk</nav><style>stylesheet</style>
    <script>script junk</script><div class="cookie-banner">Cookie junk</div>
    <h1>Useful details</h1><p>Public company content for evaluation.</p>
    <p hidden>Invisible text</p><footer>Footer junk
    <a href="mailto:hi@example.com">Contact</a></footer>
    <a href="/about#overview">About</a>
    """, "https://example.com/", 500)
    assert page.evidence.title == "Example"
    assert page.evidence.description == "Company site"
    assert page.evidence.headings == ["Useful details"]
    assert page.evidence.emails == ["hi@example.com"]
    assert "Public company content" in page.evidence.text
    assert "junk" not in page.evidence.text and "Invisible" not in page.evidence.text
    assert "https://example.com/about" in page.links


def test_deduplication_and_scope():
    assert unique_lines(" Hello   world\nhello world\n Goodbye ") == "Hello world\nGoodbye"
    assert canonical("/about#team", "https://example.com/") == "https://example.com/about"
    assert internal("https://www.example.com/about", "example.com")
    assert not internal("https://badexample.com/about", "example.com")
    assert not internal("https://example.com@evil.test/", "example.com")
    assert not internal("https://example.com:8443/", "example.com")
