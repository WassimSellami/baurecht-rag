from experiments.extract_all_baybo import (
    compute_content_hash,
    extract_deterministic_text,
)


BASE_HTML = """
<html>
  <head><title>BayBO Art. 1</title></head>
  <body>
    <header><nav>Navigation | Bayern.de | Portal v1</nav></header>
    <form><input type="hidden" name="__RequestVerificationToken" value="token_abc_123" /></form>
    <div class="docLayoutText">
      <h1>Art. 1 Anwendungsbereich</h1>
      <p>(1) Dieses Gesetz gilt für alle baulichen Anlagen und Bauprodukte.</p>
    </div>
    <footer>© 2026 Bayerische Staatskanzlei</footer>
  </body>
</html>
"""


def test_navigation_and_token_changes_stay_unchanged():
    modified_chrome_html = (
        BASE_HTML.replace("Portal v1", "Portal v2 - Wartungshinweis")
        .replace("token_abc_123", "token_xyz_999")
        .replace("© 2026", "© 2027")
    )

    assert compute_content_hash(BASE_HTML) == compute_content_hash(modified_chrome_html)


def test_article_text_change_triggers_update():
    modified_law_html = BASE_HTML.replace(
        "für alle baulichen Anlagen",
        "für bauliche Anlagen und Grundstücke",
    )

    assert compute_content_hash(BASE_HTML) != compute_content_hash(modified_law_html)


def test_whitespace_only_changes_stay_unchanged():
    reformatted_html = BASE_HTML.replace(
        "<p>(1) Dieses Gesetz gilt für alle baulichen Anlagen und Bauprodukte.</p>",
        "<p>(1)   Dieses Gesetz\n\t gilt für alle baulichen Anlagen   und Bauprodukte.</p>",
    )

    assert extract_deterministic_text(BASE_HTML) == extract_deterministic_text(
        reformatted_html
    )
    assert compute_content_hash(BASE_HTML) == compute_content_hash(reformatted_html)
