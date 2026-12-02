"""Step stubs shared by the pm_dispatch resume tests (#185).

Why a module
------------
``tests/test_pm_dispatch_flow.py`` has 403 logic lines, over the 300 target, and
``delivery_core.check_pure_function_in_big_file`` **does** cover ``tests/`` -- it
only asks "is this file's logic over the target", never where the file lives. A
new top-level function there is therefore a hard block, not a warning. Verified
by re-running ``delivery_check`` on this very move.

The stubs are also the *fixture* for "does the walk resume from the right place"
-- a property tested three times with three different starting states -- so they
belong beside the other test support, not inline in one of the tests that use
them.

The stubs **advance the record** rather than only recording their name: a stub
that leaves ``step`` unchanged makes the walk's next precondition fail, and the
test would then be measuring the stub instead of the resume logic.
"""
from __future__ import annotations

from super_agent import pm_dispatch_state as state

#: The state each stub leaves behind, and therefore which step it stands for.
LEAVES = {"check": "checked", "bind": "bound", "dispatch": "dispatched"}


def advancing_steps(path, ran):
    """``{step: callable}`` that push the record forward and note their name.

    ``ran`` is filled in call order, so a test asserts the *sequence* the walk
    chose rather than only its end state; ``path`` is the record the walk
    re-reads between steps, so the stubs must write it.
    """
    def make(name: str):
        def run(_args):
            ran.append(name)
            record = state.load(path)
            state.advance(record, LEAVES[name])
            state.save(path, record)
        return run

    return {name: make(name) for name in LEAVES}
