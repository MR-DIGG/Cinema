"""Match -- work out which local file is which catalogue title.

Four modules, in the order the stage uses them:

    parse.py    a path -> a guess at title, year, kind, season, episode
    index.py    a normalised-title index over the catalogue, built in build\\
    resolve.py  scoring, and the two bars a candidate must clear
    write.py    building matched_data.db and publishing it atomically

The stage itself lives in ``worker.py``; these four hold no state and know
nothing about progress reporting, so each can be exercised on its own.
"""

from .parse import Guess, parse_path, normalise
from .resolve import Decision, Scored, decide

__all__ = ["Guess", "parse_path", "normalise", "Decision", "Scored", "decide"]
