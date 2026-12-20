"""The settings of the store, from the environment.

The names changed from `PEOPLE_*` to `KENWEAVE_*` in the open-source release
(docs/plans/done/open-source-release-plan.md, part 4). For one release the store still reads
the old name of a setting. When only the old name is set, it wins, and the log holds a
warning that names the new name. The warning never holds a value. The old names go out
in the next release.
"""

import logging
import os

logger = logging.getLogger("kenweave")

# The old names that the store already warned about. The list is per process, so a
# process warns one time per name, also when it reads the setting many times.
_warned_old: set[str] = set()


def setting(new_name: str, old_name: str | None = None) -> str | None:
    """Read one setting: the new name first, then the old name of this release.

    Without both names, None. When only the old name is set, the old value wins, and the
    log gets a warning with the new name, never with a value. A setting of the new
    releases has no old name (the multi-user plan, step 2).
    """
    value = os.environ.get(new_name)
    if value is not None:
        return value
    if old_name is not None:
        old_value = os.environ.get(old_name)
        if old_value is not None:
            if old_name not in _warned_old:
                _warned_old.add(old_name)
                logger.warning(
                    "The setting %s is a name of the old release. Use %s instead.",
                    old_name,
                    new_name,
                )
            return old_value
    return None
