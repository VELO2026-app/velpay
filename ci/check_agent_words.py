"""No word of an agent outside its adapter (TZ 3.9, par0 3, par0 10).

    python ci/check_agent_words.py              check, print every finding
    python ci/check_agent_words.py --selftest   planted defects must be found

An agent is not special: its name and the terms of its API live only in the
directory of its adapter and of the adapter's tests; the core, the models, the
migrations, the API and the facts know none of them. Each adapter declares its
agent's words itself, in its own directory:

    backend/app/agents/<adapter>/words.txt      one word a line; # a comment
    backend/tests/agents/<adapter>/             the adapter's tests

A word of the adapter ``A`` found anywhere else -- in the path or the text of
any file git lists, another adapter's directory too -- is a finding. A word is
found from the start of a word, any case, as the guard of the clients' words
finds its words (``starts_word`` of ci/check_consumer_words.py, one rule for
both): ``wordpay`` finds ``WordPay`` and ``callWordpay``, not ``xwordpay``.

The form is checked too: a directory of an adapter without ``words.txt``, a
dictionary with no word, a word with a space or a dictionary that is not
UTF-8 are findings. A file that is not UTF-8 cannot be read for words and is
a finding; a listing with no file is a finding: a check that reads nothing
proves nothing.

With no adapter (DM-254: the skeleton has none) there is no word to look
for; what is checked then is the form -- that no directory of an adapter goes
without its dictionary -- and that the listing is not empty. The run says so.
"""

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import PurePosixPath

from check_consumer_words import ROOT, starts_word, tree

SELF = "ci/check_agent_words.py"
ADAPTERS = "backend/app/agents"
ADAPTER_TESTS = "backend/tests/agents"
DICTIONARY = "words.txt"

Files = Sequence[tuple[str, bytes | None]]


def adapters(files: Files) -> list[str]:
    """The adapters: every directory right under ``ADAPTERS`` holding a file."""
    names: set[str] = set()
    for path, _ in files:
        parts = PurePosixPath(path).parts
        base = PurePosixPath(ADAPTERS).parts
        if len(parts) > len(base) + 1 and parts[: len(base)] == base:
            names.add(parts[len(base)])
    return sorted(names)


def dictionaries(
    files: Files, names: Sequence[str]
) -> tuple[dict[str, list[str]], list[str]]:
    """The words of every adapter and the findings of their form."""
    content = dict(files)
    words: dict[str, list[str]] = {}
    findings: list[str] = []
    for name in names:
        path = f"{ADAPTERS}/{name}/{DICTIONARY}"
        raw = content.get(path)
        if path not in content or raw is None:
            findings.append(f"{ADAPTERS}/{name}: an adapter without {DICTIONARY}")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            findings.append(f"{path}: not UTF-8, its words cannot be read")
            continue
        found: list[str] = []
        for number, line in enumerate(text.splitlines(), start=1):
            word = line.split("#", 1)[0].strip()
            if not word:
                continue
            if len(word.split()) != 1:
                findings.append(f"{path}:{number}: not one word: {word!r}")
                continue
            found.append(word.lower())
        if not found:
            findings.append(f"{path}: no word -- the adapter declares nothing")
        words[name] = found
    return words, findings


def _own(path: str, name: str) -> bool:
    """Whether ``path`` is in the directory of the adapter ``name`` or of its
    tests: the only places its words may be."""
    return path.startswith((f"{ADAPTERS}/{name}/", f"{ADAPTER_TESTS}/{name}/"))


def _found(text: str, word: str) -> bool:
    """Whether ``word`` starts a word somewhere in ``text``, any case."""
    at = re.compile(f"(?={re.escape(word)})", re.IGNORECASE)
    return any(starts_word(text, m.start()) for m in at.finditer(text))


def scan(files: Files) -> tuple[list[str], str]:
    """Every finding in ``files`` and a line of what was checked."""
    names = adapters(files)
    words, findings = dictionaries(files, names)
    checked = 0
    for path, raw in files:
        if path == SELF:
            continue
        checked += 1
        if raw is None:
            findings.append(f"{path}: listed, but not there to read")
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            findings.append(f"{path}: not UTF-8, cannot be read for words")
            continue
        for name, own in words.items():
            if _own(path, name):
                continue
            for word in own:
                if _found(path, word):
                    findings.append(f"{path}: path has {word!r} of the adapter {name}")
                for number, line in enumerate(text.splitlines(), start=1):
                    if _found(line, word):
                        findings.append(
                            f"{path}:{number}: {word!r} of the adapter {name}"
                        )
    if checked == 0:
        findings.append("no file to read: nothing was checked")
    count = sum(len(own) for own in words.values())
    if names:
        done = (
            f"{checked} files, {len(names)} adapters, {count} words,"
            " no word outside its adapter"
        )
    else:
        done = (
            f"{checked} files, no adapter under {ADAPTERS}: no word to look for,"
            " the form is checked"
        )
    return findings, done


def check() -> int:
    """Print every finding; 1 if there is any."""
    findings, done = scan(tree(ROOT))
    for finding in findings:
        print(finding, file=sys.stderr)
    if not findings:
        print(done)
    return 1 if findings else 0


FAKE = f"{ADAPTERS}/wordpay"
FAKE_WORDS = f"{FAKE}/{DICTIONARY}"
OTHER = f"{ADAPTERS}/secondpay"
WORDS = b"# the agent and its terms\nwordpay\nmerchantWordKey\n"
ADAPTER = [
    (FAKE_WORDS, WORDS),
    (f"{FAKE}/__init__.py", b'"""The adapter of WordPay."""\n'),
    (f"{FAKE}/client.py", b"MERCHANT_WORD_KEY = 'merchantWordKey'\n"),
    (f"{ADAPTER_TESTS}/wordpay/test_client.py", b"def test_wordpay(): ...\n"),
]

# name -> (files added to the tree, whether a finding is due)
CASES: dict[str, tuple[Sequence[tuple[str, bytes | None]], bool]] = {
    "an adapter with its words at home": (ADAPTER, False),
    "a name in the core": (
        [*ADAPTER, ("backend/app/core.py", b"AGENT = 'wordpay'\n")],
        True,
    ),
    "a term in the core": (
        [*ADAPTER, ("backend/app/core.py", b"key = data['merchantWordKey']\n")],
        True,
    ),
    "a name in any case": (
        [*ADAPTER, ("backend/app/core.py", b"# WORDPAY answers late\n")],
        True,
    ),
    "a name starting a camelCase word": (
        [*ADAPTER, ("backend/app/core.py", b"callWordpay()\n")],
        True,
    ),
    "a name in a path": ([*ADAPTER, ("backend/app/wordpay_map.py", b"x = 1\n")], True),
    "a name in a migration": (
        [*ADAPTER, ("backend/migrations/versions/x.py", b"# wordpay ids\n")],
        True,
    ),
    "a name in a document": ([*ADAPTER, ("docs/agents.md", b"# WordPay\n")], True),
    "a name in a test of the core": (
        [*ADAPTER, ("backend/tests/test_core.py", b"'wordpay'\n")],
        True,
    ),
    "a name in another adapter": (
        [
            *ADAPTER,
            (f"{OTHER}/{DICTIONARY}", b"secondpay\n"),
            (f"{OTHER}/client.py", b"# not wordpay\n"),
        ],
        True,
    ),
    "a name in the interface": (
        [*ADAPTER, (f"{ADAPTERS}/interface.py", b"# wordpay\n")],
        True,
    ),
    "a name in the registry": (
        [*ADAPTER, (f"{ADAPTERS}/registry.py", b"# finds wordpay\n")],
        True,
    ),
    "a name in the boundary": (
        [*ADAPTER, (f"{ADAPTERS}/boundary.py", b"# wordpay times out\n")],
        True,
    ),
    "an adapter without its dictionary": (
        [(f"{FAKE}/client.py", b"x = 1\n")],
        True,
    ),
    "a dictionary of comments only": (
        [(FAKE_WORDS, b"# nothing\n\n"), (f"{FAKE}/client.py", b"x = 1\n")],
        True,
    ),
    "a dictionary with two words a line": (
        [(FAKE_WORDS, b"word pay\n"), (f"{FAKE}/client.py", b"x = 1\n")],
        True,
    ),
    "a dictionary not UTF-8": (
        [(FAKE_WORDS, b"\xff\xfe"), (f"{FAKE}/client.py", b"x = 1\n")],
        True,
    ),
    "a file not UTF-8": ([("planted.bin", b"\xff\xfe\x00")], True),
    "listed, not there": ([("planted.txt", None)], True),
    "a name inside another word": (
        [*ADAPTER, ("backend/app/core.py", b"x = 'xwordpayx'\n")],
        False,
    ),
}


def selftest() -> int:
    """The tree must pass, an empty listing must not; each planted defect
    must be found and each planted clean tree must pass."""
    files = tree(ROOT)
    if SELF not in {path for path, _ in files}:
        print(f"selftest: {SELF} is not listed: the exclusion is untested")
        return 1
    if scan(files)[0]:
        print("selftest: the tree itself does not pass", file=sys.stderr)
        return 1
    if not scan([])[0]:
        print("selftest: an empty listing passed", file=sys.stderr)
        return 1
    wrong: list[str] = []
    for name, (added, due) in CASES.items():
        found, _ = scan([*files, *added])
        if bool(found) != due:
            wrong.append(name)
        else:
            print(f"selftest: {name!r} {'found: ' + found[0] if found else 'passed'}")
    for name in wrong:
        print(f"selftest: planted case {name!r} came out wrong", file=sys.stderr)
    return 1 if wrong else 0


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python ci/check_agent_words.py")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args(argv)
    return selftest() if args.selftest else check()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
