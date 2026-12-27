"""Sorts what the final review leaves open: a question only the user can answer, or a small detail that is decided for them.

The reviewer marks them in its answer, `QUESTION: ...` with `OPTION:` lines under it, or `DECIDED: question -> answer`.
What it may decide depends on `questions` in the settings. A prompt is only a request, so settle() checks it too."""
import re

LEVELS = ("all", "important", "stuck")
RISKY = re.compile(r"delet|eras|wip(e|ing)\b|publish|deploy|releas|pull request|money|\bpa(y|id)|\bbuy|purchas|subscri|\$ ?\d|"
                   r"password|credential|secret|api key|access token|personal data|private (data|key|info|repo)|security|licen[cs]e|"
                   r"^(?=.*\b(merg|push))(?=.*\b(branch|main|master|remote|origin|commit))", re.I)
_ASK = """put it on its own line starting with `QUESTION:`, in plain words for someone who does not know the code. When there is
one question, add two or three possible answers below it, the one you suggest first, each a short instruction on its own line
starting with `OPTION:`."""
_DECIDE = """Decide {what} yourself, the way that fits the code there is and changes least. Write each on its own line as
`DECIDED: <the question> -> <your answer, and why in a few words>`, in plain words for someone who does not know the code. When the
code has to change for it, that is a finding: say so and answer `VERDICT: FAIL`.
Never decide anything about money, deleting, publishing, merging, pull requests, passwords, private data or security, or that needs
files the task does not allow. For {rest}, """ + _ASK
RULES = {
    "all": "When a finding needs a decision from the user rather than a code fix (design, scope, behaviour the task leaves open),\n" + _ASK,
    "important": _DECIDE.format(what="small things the task leaves open (a wording, a limit, an edge case, what else could be covered)",
                                rest="those, and for a choice the user would clearly notice or could not easily undo"),
    "stuck": _DECIDE.format(what="what the task leaves open", rest="those, and only when there is no way to go on without the user"),
}


def _lines(text, mark):
    return [m.strip() for m in re.findall(rf"^[\s>*-]*{mark}:\**[ \t]*(.+)$", text or "", re.M)]


def questions(text):
    return list(dict.fromkeys(_lines(text, "QUESTION")))


def decided(text):
    """[(question, answer)] of the DECIDED lines; one without an answer decides nothing."""
    pairs = [line.partition("->") for line in _lines(text, "DECIDED")]
    return list(dict.fromkeys((q.strip(), a.strip()) for q, _, a in pairs if q.strip() and a.strip()))


def settle(text, level):
    """The reviewer's answer with each open point where it belongs: what could hurt, or more than `level` allows, is a question."""
    def ask(line):
        question, _, answer = (part.strip() for part in line[1].partition("->"))
        if answer and level != "all" and not RISKY.search(line[1]):
            return line[0]
        return f"QUESTION: {question or answer}" + (f"\nOPTION: {answer}\nOPTION: Leave it as it is" if question and answer else "")

    text = re.sub(r"^[\s>*-]*DECIDED:\**[ \t]*(.+)$", lambda m: ("\n" * (len(m[0]) - len(m[0].lstrip("\n")))) + ask(m), text, flags=re.M)
    asked, options = questions(text), _lines(text, "OPTION")
    if level == "stuck" and len(asked) == 1 and options and not RISKY.search(" ".join([asked[0], *options])):
        text = re.sub(r"^[\s>*-]*OPTION:.*\n?", "", text, flags=re.M)
        text = re.sub(r"^[\s>*-]*QUESTION:.*$", lambda _: f"DECIDED: {asked[0]} -> {options[0]}", text, count=1, flags=re.M)
    return text
