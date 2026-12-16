# StarPilot's model compiler (starpilot/models/compile.py) with the tinygrad of the tree, the one that modeld
# loads with on the PC. As a module, compile.py does not select its legacy runtime (its __main__ block), and
# require_compiler() would refuse to run without it.
import sys

from openpilot.starpilot.models.runtime_bridge import runtime

runtime.require_compiler = lambda: None
from openpilot.starpilot.models import compile

sys.exit(compile.main())
