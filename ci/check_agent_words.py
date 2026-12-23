"""No word of an agent outside its adapter (TZ 3.9, par0 3, par0 10).

    python ci/check_agent_words.py              check, print every finding
    python ci/check_agent_words.py --selftest   planted defects must be found

An agent is not special: its name and the terms of its API live only in its
data and its tests; the core, the bricks, the models, the migrations, the API
and the facts know none of them. An agent is a file of the configuration
package (DM-371), and velpay holds one among the agent's tests -- the package
of the tests, of the same form; its ``words`` are the dictionary. The one
package of an agent in the code, the measurement of a form (DM-368), declares
its words in its own directory:

    backend/tests/agents/<agent>/package/agents/<agent>.yaml    words: [...]
    backend/app/agents/<agent>/words.txt       one word a line; # a comment

``backend/app/agents/bricks`` is no agent (``BRICKS``): the code every agent
is made of has no word and may hold none.

A word of the agent ``A`` found anywhere else than in ``backend/app/agents/A/``
and ``backend/tests/agents/A/`` -- in the path or the text of
any file git lists, another adapter's directory too -- is a finding. A word is
found from the start of a word, any case, as the guard of the clients' words
finds its words (``starts_word`` of ci/check_consumer_words.py, one rule for
both): ``wordpay`` finds ``WordPay`` and ``callWordpay``, not ``xwordpay``.

The form is checked too: a directory of an agent without its dictionary, a
dictionary with no word, a word with a space, a dictionary that is not UTF-8
or whose file is no YAML of ``words`` are findings; so is no dictionary at
all: with no word to look for the check would prove nothing. A file that is
not UTF-8 cannot be read for words and is a finding; a listing with no file is
a finding: a check that reads nothing proves nothing.

"""

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import PurePosixPath

import yaml

from check_consumer_words import ROOT, starts_word, tree

SELF = "ci/check_agent_words.py"
ADAPTERS = "backend/app/agents"
ADAPTER_TESTS = "backend/tests/agents"
DICTIONARY = "words.txt"
BRICKS = "bricks"

Files = Sequence[tuple[str, bytes | None]]


def _under(files: Files, base: str) -> set[str]:
    """Every directory right under ``base`` holding a file, the bricks not."""
    names: set[str] = set()
    for path, _ in files:
        parts = PurePosixPath(path).parts
        root = PurePosixPath(base).parts
        if len(parts) > len(root) + 1 and parts[: len(root)] == root:
            names.add(parts[len(root)])
    return names - {BRICKS}


def data_of(name: str) -> str:
    """The file of the agent ``name`` in the package of its tests."""
    return f"{ADAPTER_TESTS}/{name}/package/agents/{name}.yaml"


def adapters(files: Files) -> list[str]:
    """The agents: a directory of the code or of the tests of one."""
    return sorted(_under(files, ADAPTERS) | _under(files, ADAPTER_TESTS))


def _lines(text: str) -> list[tuple[int, str]]:
    """The words of a ``words.txt`` with the number of their line."""
    found = []
    for number, line in enumerate(text.splitlines(), start=1):
        word = line.split("#", 1)[0].strip()
        if word:
            found.append((number, word))
    return found


def _listed(text: str) -> list[tuple[int, str]]:
    """The ``words`` of the file of an agent, numbered from 1; ``ValueError``
    if it holds no list of texts under that name."""
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ValueError("not YAML") from error
    words = document.get("words") if isinstance(document, dict) else None
    if not isinstance(words, list) or not all(isinstance(w, str) for w in words):
        raise ValueError("no list of words")
    return list(enumerate(words, start=1))


def dictionaries(
    files: Files, names: Sequence[str]
) -> tuple[dict[str, list[str]], list[str]]:
    """The words of every agent and the findings of their form."""
    content = dict(files)
    words: dict[str, list[str]] = {}
    findings: list[str] = []
    for name in names:
        kinds = ((f"{ADAPTERS}/{name}/{DICTIONARY}", _lines), (data_of(name), _listed))
        there = [(path, read) for path, read in kinds if content.get(path) is not None]
        if not there:
            findings.append(f"{name}: an agent without its dictionary")
            continue
        found: list[str] = []
        for path, read in there:
            try:
                numbered = read((content[path] or b"").decode("utf-8"))
            except UnicodeDecodeError:
                findings.append(f"{path}: not UTF-8, its words cannot be read")
                continue
            except ValueError as error:
                findings.append(f"{path}: {error}")
                continue
            if not numbered:
                findings.append(f"{path}: no word -- the agent declares nothing")
            for number, word in numbered:
                if len(word.split()) != 1:
                    findings.append(f"{path}:{number}: not one word: {word!r}")
                    continue
                found.append(word.lower())
        words[name] = found
    return words, findings


def _own(path: str, name: str) -> bool:
    """Whether ``path`` is in the directory of the agent ``name`` or of its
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
                    findings.append(f"{path}: path has {word!r} of the agent {name}")
                for number, line in enumerate(text.splitlines(), start=1):
                    if _found(line, word):
                        findings.append(
                            f"{path}:{number}: {word!r} of the agent {name}"
                        )
    if checked == 0:
        findings.append("no file to read: nothing was checked")
    count = sum(len(own) for own in words.values())
    if count == 0:
        findings.append("no word of an agent: nothing was looked for")
    done = (
        f"{checked} files, {len(names)} agents, {count} words,"
        " no word outside its agent"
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

DATA = data_of("datapay")
AS_DATA = [
    (DATA, b"# the agent\nwords: [datapay, merchantDataKey]\n"),
    (f"{ADAPTER_TESTS}/datapay/test_x.py", b"KEY = 'merchantDataKey'\n"),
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
    "an agent as data with its words at home": (AS_DATA, False),
    "a name of an agent as data in the core": (
        [*AS_DATA, ("backend/app/core.py", b"AGENT = 'datapay'\n")],
        True,
    ),
    "a term of an agent as data in the bricks": (
        [*AS_DATA, (f"{ADAPTERS}/{BRICKS}/adapter.py", b"x = 'merchantDataKey'\n")],
        True,
    ),
    "a term of an agent as data in the tests of the bricks": (
        [*AS_DATA, (f"{ADAPTER_TESTS}/{BRICKS}/test_x.py", b"'merchantDataKey'\n")],
        True,
    ),
    "a term of an agent as data in another agent's tests": (
        [*AS_DATA, *ADAPTER, (f"{ADAPTER_TESTS}/wordpay/x.py", b"# datapay\n")],
        True,
    ),
    "an agent as data without its file": (
        [(f"{ADAPTER_TESTS}/datapay/test_x.py", b"x = 1\n")],
        True,
    ),
    "an agent as data without words": (
        [(DATA, b"params: {}\n")],
        True,
    ),
    "an agent as data with an empty list of words": ([(DATA, b"words: []\n")], True),
    "an agent as data not YAML": ([(DATA, b"words: [\n")], True),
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
    if not scan([(SELF, b""), ("backend/app/core.py", b"x = 1\n")])[0]:
        print("selftest: a tree with no dictionary passed", file=sys.stderr)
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
