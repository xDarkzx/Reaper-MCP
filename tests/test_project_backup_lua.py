"""project_backup only reports a backup that is really on disk.

REAPER's Main_SaveProjectEx returns nothing, and the handler answered
saved=true unconditionally (noted in #54). ensure_backup trusts that answer
before a destructive tool runs, so a failed save has to be an error.
"""

from pathlib import Path

import pytest

LUA_SRC = Path(__file__).resolve().parent.parent / "reaper_scripts" / "reaper_mcp_server.lua"


def _backup(writes_file: bool):
    lupa = pytest.importorskip("lupa")
    source = LUA_SRC.read_text(encoding="utf-8")
    start = source.index("function project.project_backup(p)")
    end = source.index("\nend\n", start)
    rt = lupa.LuaRuntime()
    rt.execute(f"""
    project = {{}}
    written = {{}}
    reaper = {{
      Main_SaveProjectEx = function(proj, path, opts)
        if {str(writes_file).lower()} then written[path] = true end
      end,
      file_exists = function(path) return written[path] == true end,
    }}
    """)
    rt.execute(source[start:end] + "\nend\n")
    fn = rt.eval("""function()
      local r, err = project.project_backup({path = "C:/p/song.mcp-backup-1.rpp"})
      return r, err
    end""")
    return fn()


def test_a_written_backup_is_reported_saved():
    result, err = _backup(writes_file=True)
    assert err is None
    assert result["saved"] is True


def test_a_save_that_wrote_nothing_is_an_error():
    result, err = _backup(writes_file=False)
    assert result is None
    assert "not written" in err
