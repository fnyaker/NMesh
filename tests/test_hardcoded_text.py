"""The search for untranslated text finds what it says it does."""

from tests.tools.hardcoded_text import in_script, js_strings, _in_markup


def test_a_sentence_in_the_script_is_found_and_a_key_is_not():
    source = """
// A comment about some English words
const a = 'No such thing here';
const b = t("console.a_key_not_a_sentence"), c = t('fleet.x', {name: "x"});
const d = '<p class="muted small">Words between tags</p>';
const e = '<p data-i18n="a.b">Words the catalogue holds</p>' + $("a b c");
const f = /it's "not" a string/.test(a) ? `Three ${b} plain words` : "flex row gap-2";
"""
    assert in_script(source) == [(3, "No such thing here"), (5, "Words between tags"),
                                 (7, "Three plain words")]


def test_markup_counts_a_single_word():
    assert _in_markup('<h2>Peers</h2><b data-i18n="x">Peers</b><code>rm it</code>'
                      '<i translate="no">Name</i><b>TCP</b>', True) == [(1, "Peers")]


def test_the_strings_are_cut_where_the_language_cuts_them():
    source = "a = b / 2; c = '//'; d = \"it's\"; /* ' */ e = [/'/, 'x\\'y'];"
    assert [said for _at, said, _before in js_strings(source)] == ["//", "it's", "x'y"]
