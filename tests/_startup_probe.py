import asyncio, sys, time, tempfile, os
t0=time.perf_counter()
from pathlib import Path
_td = tempfile.TemporaryDirectory()
tmp = Path(_td.name); (tmp/"ws").mkdir(); (tmp/"home").mkdir()
(tmp/"models.toml").write_text('[models.m]\nbase_url = "http://127.0.0.1:9/v1"\ntool_mode = "native"\nmodel = "x"\n')
from trigami.tui.core import Backend
from trigami.tui.app import TrigamiTui
t1=time.perf_counter()
async def main():
    b=Backend(home=tmp/"home", models_arg=str(tmp/"models.toml"), model="m", workspace=tmp/"ws", trust_env=False)
    app=TrigamiTui(b)
    async with app.run_test(size=(100,30)) as pilot:
        await pilot.pause()
        t2=time.perf_counter()
    b.shutdown()
    return t2
t2=asyncio.run(main())
_td.cleanup()
print(f"imports {t1-t0:.2f}s, first frame {t2-t0:.2f}s", file=sys.stderr)
