"""google/textfsm#151: a Value whose group did not take part in the match.

When a rule matches through an alternation branch without the Value's group
(`^$boo|zz`), textfsm 2.1.1 assigns None: List values gain a literal None
and Filldown memory is wiped. Main leaves the Value unchanged.

The fix is unreleased and breaks 28 ntc-templates tests, so textfsm2 keeps
the 2.1.1 behaviour by default; TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=1 (or
TextFSM.SKIP_NONPARTICIPATING_GROUPS) opts in to main's
(docs/explanation/compatibility.md).
"""

import io
from types import ModuleType

ISSUE = 151
TITLE = 'Non-participating alternation group assigns None'
EXPECTED = {
  '2.1.1': "[[['one', None], '']]",
  'main': "[[['one'], '']]",
  'textfsm2': "[[['one', None], '']]",
  'textfsm2-opt-in': "[[['one'], '']]",
}

# From upstream's testAlternationWithoutValueGroup.
TEMPLATE = (
  'Value List boo (on.)\n'
  'Value hoo (tw.)\n\n'
  'Start\n'
  '  ^$boo\n'
  '  ^$boo|zz -> Next.Record\n'
)


def observe(textfsm: ModuleType) -> str:
  return repr(textfsm.TextFSM(io.StringIO(TEMPLATE)).ParseText('one\nzz'))


if __name__ == '__main__':
  import _impl

  print(observe(_impl.load()))
