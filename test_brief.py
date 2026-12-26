import sqlite3

from learnwithai import library, providers


def pages(*texts):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE passages(book INTEGER, page INTEGER, content TEXT)")
    c.executemany(
        "INSERT INTO passages VALUES(1,?,?)", list(enumerate(texts, start=1))
    )
    return c


def test_sentence_cut_by_page_break_is_completed():
    c = pages("The divergence between two Gaussians is", "a squared error. More text")
    tail = library.carried_over(c, 1, 1, "between two Gaussians is")
    assert tail == "\n(continues on PDF p. 2)\na squared error."


def test_nothing_is_added_when_not_needed():
    c = pages("A finished sentence.", "Next page. More.")
    assert library.carried_over(c, 1, 1, "A finished sentence.") == ""
    # An excerpt from the middle of a page was cut by length, not by the page.
    c = pages("Start of a page that runs on to more words", "Next page. More.")
    assert library.carried_over(c, 1, 1, "Start of a page") == ""
    # The last page has nothing to continue onto.
    assert library.carried_over(c, 1, 2, "Next page and") == ""


def test_context_size_is_none_without_a_server():
    assert providers.Llama().context(9) is None
