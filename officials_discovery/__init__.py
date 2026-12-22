"""Free discovery of sitting state and local officials from public pages.

No model, no paid search: plain HTTP to official rosters, parsed by one small
adapter per source. ``python -m officials_discovery ar`` writes
``web/src/lib/officials/states/ar.json`` against ``shared.state_officials``.

* ``fetch``, ``text``, ``privacy``, ``build``, ``output``: the framework, the same for every state.
* ``adapters``: sources that cover many states (Open States, Tally ENR results).
* ``states/<code>``: what one state has, where it is published and who settles a conflict.
"""
