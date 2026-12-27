"""Black-box scenarios driving an ``sptmod`` binary as a child process.

Nothing in this package imports ``sptmod`` or ``tests``: a port of sptmod to
another language has to pass these scenarios unchanged. Runtime needs are the
standard library, pytest, pytest-timeout and psutil.

Run it from the repository root, naming the binary to test::

    uv run pytest blackbox --sptmod-binary=.venv/bin/sptmod

The harness works without pytest as well, which is how ``apptest`` uses it::

    with FakeForge() as forge:
        environment = IsolatedEnvironment(directory, forge)
        game = build_game(directory / "game", SPT_41)
        variables = environment.variables()

Modules:

- :mod:`blackbox.forge` -- the fake Forge and SPT release source
- :mod:`blackbox.http_server` -- the recording HTTP server and its faults
- :mod:`blackbox.isolation` -- the environment of every child process
- :mod:`blackbox.game` -- synthetic game folders and SPT release archives
- :mod:`blackbox.archives` -- synthetic mods in several versions
- :mod:`blackbox.snapshot` -- full-tree comparison
- :mod:`blackbox.driver` -- calling the binary and checking its state
- :mod:`blackbox.operations` -- the mod operations through CLI and RPC alike
- :mod:`blackbox.spt_releases` -- SPT releases and changing between them
- :mod:`blackbox.older_setup` -- folders set up by older sptmod versions
- :mod:`blackbox.played_profiles` -- profiles using the content of mods
- :mod:`blackbox.scenario_processes` -- finding and ending what a scenario started
- :mod:`blackbox.launch_stubs`, :mod:`blackbox.stub_programs` -- stand-ins for
  the SPT server, umu and the game
- :mod:`blackbox.launch_scenario` -- launching and stopping a game on stubs
- :mod:`blackbox.stub_git`, :mod:`blackbox.stub_git_program` -- a git that
  stops or fails at a chosen step of an operation
- :mod:`blackbox.interruption_sweep` -- interrupting an operation at every step
- :mod:`blackbox.interrupted_scenario` -- the operations that get interrupted
  and the state they may leave
- :mod:`blackbox.live_game` -- the player's own game and where it is found
- :mod:`blackbox.new_installation` -- creating a new installation from it,
  interrupting that, and the state it may leave
- :mod:`blackbox.known_bugs` -- markers for scenarios exposing an open bug
"""
