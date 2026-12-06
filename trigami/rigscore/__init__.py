"""Trigami Rig Score, harness side (ARCHITECTURE 1.16). The open interface (`interface.py`: a rig
description and a harness in, sub-scores and a 0-1000 total out), the PUBLIC sample suite (`suite.py`)
and the code that runs it in a throwaway folder (`live.py`). The closed `trigami_score` module with the
hidden, rotating suite is not built here; every result says "Score v1 (sample suite)".

Nothing in this package runs by itself, uploads anything or makes a network call besides the model
endpoint the user chose."""
