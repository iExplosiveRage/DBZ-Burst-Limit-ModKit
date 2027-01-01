"""Command line: python -m blmodkit <command> ...   (python -m blmodkit <command> --help for details)"""
import argparse
import os
import sys

from . import __version__
from .util import KitError, info, load_config, save_config


def _moves(s):
    return [x for x in s.replace(",", " ").split() if x]


def _pair(s):
    from .art import parse_pair
    return parse_pair(s, "value")


def _box(s):
    try:
        v = [int(x) for x in s.split(",")]
        assert len(v) == 4
        return tuple(v)
    except (ValueError, AssertionError):
        raise argparse.ArgumentTypeError("expected X0,Y0,X1,Y1")


def cmd_config(a):
    cfg = load_config()
    if a.game:
        from .game import find_cpk
        cpk, root = find_cpk(a.game)
        if not cpk:
            raise KitError("no LONG2DATA_US.CPK found in or under %s" % a.game)
        cfg["game"] = os.path.abspath(a.game)
        save_config(cfg)
        info("Saved: game = %s (archive %s)" % (cfg["game"], cpk))
    else:
        info("game = %s" % cfg.get("game", "(not set)"))


def cmd_extract(a):
    from .extract import run
    from .game import Game
    run(Game(a.game), a.out, a.char, a.filter, a.list)


def cmd_new_slot(a):
    from .game import Game
    from .newslot import run
    run(Game(a.game), a.base, a.code, a.name, a.out, a.colours, a.max_form, a.author, a.force, a.enable)


def cmd_art(a):
    from .art import run
    run(a.src, a.mod, a.slot, a.face, a.face_size, a.subject, a.zoom, a.style, a.colours, a.ink, a.crop, a.flip,
        a.bg_tolerance, a.card_zoom, a.portrait_zoom, a.hud_zoom, a.card_shift or (0, 0),
        a.portrait_shift or (0, 0), a.hud_shift or (0, 0), a.only)


def cmd_check(a):
    from .check import run
    from .game import Game
    game = None
    try:
        game = Game(a.game)
    except KitError as e:
        info("NOTE: %s\n      (checks that compare with the game are skipped)" % e)
    ok = run(a.mod, game, a.mods_dir)
    sys.exit(0 if ok else 1)


def cmd_recolor(a):
    if a.move:
        from .movefx import run as run_move
        if a.aura_scale != 1.0:
            raise KitError("--aura-scale is for the whole slot - leave --move out")
        run_move(a.mod, a.move, a.hue, a.saturation, a.keep_earthy, a.only, a.slot, a.dry_run)
        return
    from .fx import run
    from .game import Game
    run(Game(a.game), a.mod, a.hue, a.slot, a.saturation, a.source, a.keep_earthy, a.aura_scale, a.dry_run)


def cmd_fix_textures(a):
    from .fixtex import run
    from .game import Game
    game = None
    try:
        game = Game(a.game)
    except KitError as e:
        info("NOTE: %s" % e)
    run(a.mod, game, a.dry_run)


def cmd_hits(a):
    from .game import Game
    from .hits.report import run
    run(Game(a.game), a.mod, a.slot, a.dummies, a.verbose, a.json, a.baseline)


def cmd_import_model(a):
    from .model.cli import run
    run(a)


def cmd_moves(a):
    from . import moves as M
    if a.action == "list":
        M.run_list(a.mod, a.slot, a.all, a.strings)
    elif a.action == "speed":
        M.run_speed(a.mod, a.move, a.rate, a.startup, a.first, a.last, a.only, a.slot, a.dry_run)
    elif a.action == "damage":
        M.run_damage(a.mod, a.move, a.scale, a.only, a.slot, a.dry_run)
    else:
        from .game import Game
        if a.action == "animation":
            M.run_animation(Game(a.game), a.mod, a.move, a.source, a.active, None, a.keep_speed, a.only, a.slot,
                            a.dry_run)
        else:
            M.run_reset(Game(a.game), a.mod, a.slot, a.dry_run)


def cmd_voice(a):
    from . import voice as V
    if a.action == "list":
        V.run_list(a.mod, a.slot)
    elif a.action == "export":
        V.run_export(a.mod, a.out, a.cue, a.lang, a.slot)
    elif a.action == "set":
        V.run_set(a.mod, a.cue, a.wav, a.wav_jp, a.keep_level, a.lips, a.slot, a.dry_run)
    elif a.action == "reset":
        from .game import Game
        V.run_reset(Game(a.game), a.mod, a.slot, a.dry_run)
    else:
        V.run_add(a.mod, a.move, a.wav, a.frame, a.wav_jp, a.keep_level, a.lips, a.keep_shout, a.only, a.slot,
                  a.dry_run)


def cmd_gui(a):
    try:
        from .gui import main as gui_main
    except ImportError as e:
        raise KitError("the GUI needs tkinter (part of the standard Python installer from python.org): %s" % e)
    gui_main()


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="python -m blmodkit",
        description="blmodkit %s - extra-character slot mods for DBZ Burst Limit (PC recompilation). "
                    "Every game file comes from YOUR copy of the game." % __version__)
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    game_help = ("your game: the game_data_root folder (default.xex + LONG2DATA), the LONG2DATA_US.CPK, or "
                 "the burstlimit.exe folder; default: the one saved with `config --game`")

    s = sub.add_parser("gui", help="open the graphical interface (same functions as the commands)")
    s.set_defaults(fn=cmd_gui)

    s = sub.add_parser("config", help="remember where your game is")
    s.add_argument("--game", help=game_help)
    s.set_defaults(fn=cmd_config)

    s = sub.add_parser("extract", help="copy a character's files out of your game's archive")
    s.add_argument("--game", help=game_help)
    s.add_argument("--out", required=True, help="folder to write into (archive paths are kept)")
    s.add_argument("--char", action="append", help="character code (GOK, VGT, ...); repeat for more. "
                   "Without --char/--filter: everything")
    s.add_argument("--filter", help="only paths containing this text (e.g. BUFAC_)")
    s.add_argument("--list", action="store_true", help="only list the files")
    s.set_defaults(fn=cmd_extract)

    s = sub.add_parser("new-slot", help="make a new extra-character mod from a game character")
    s.add_argument("--game", help=game_help)
    s.add_argument("--base", required=True, help="the character it starts from and plays as: code (VGT) or id")
    s.add_argument("--code", required=True, help="the new 3-letter file code (A-Z, 0-9), e.g. TST")
    s.add_argument("--name", help="name on the character select (ASCII)")
    s.add_argument("--out", required=True, help="the new mod folder, e.g. <game>\\mods\\Test_Vegeta")
    s.add_argument("--colours", "--colors", type=int, help="number of colours (default: all the base has)")
    s.add_argument("--max-form", type=int, default=0, help="highest form (0 = no transformations; default 0)")
    s.add_argument("--author", default="", help="for mod.toml")
    s.add_argument("--enable", action="store_true", help="also switch it on in the mods folder's mods.toml")
    s.add_argument("--force", action="store_true", help="write into an existing folder")
    s.set_defaults(fn=cmd_new_slot)

    s = sub.add_parser("art", help="card / big picture / HUD face from one picture, installed into the mod")
    s.add_argument("--src", required=True, help="your picture (PNG with transparency is best)")
    s.add_argument("--mod", required=True, help="the slot mod folder")
    s.add_argument("--slot", help="slot code when slot.toml has several")
    s.add_argument("--face", type=_pair, help="X,Y of the point between the eyes in --src (pixels)")
    s.add_argument("--face-size", type=float, help="eyes-to-chin distance in --src (pixels)")
    s.add_argument("--subject", default="full", choices=("full", "bust", "head"),
                   help="what the picture shows, for the face guess (default full body)")
    s.add_argument("--zoom", type=float, default=1.0, help="zoom all three (1.0 = the game's framing)")
    s.add_argument("--card-zoom", type=float, default=1.0)
    s.add_argument("--portrait-zoom", type=float, default=1.0)
    s.add_argument("--hud-zoom", type=float, default=1.0)
    s.add_argument("--card-shift", type=_pair, help="move the face on the card by DX,DY output pixels")
    s.add_argument("--portrait-shift", type=_pair)
    s.add_argument("--hud-shift", type=_pair)
    s.add_argument("--style", default="cel", choices=("cel", "flat", "none"))
    s.add_argument("--colours", "--colors", type=int, default=12, help="palette size for --style cel")
    s.add_argument("--ink", type=float, default=55.0, help="darkness (0-255) below which pixels become line art")
    s.add_argument("--crop", type=_box, help="X0,Y0,X1,Y1: use only this part of --src")
    s.add_argument("--flip", action="store_true", help="mirror the picture (the game wants the face turned right)")
    s.add_argument("--bg-tolerance", type=int, default=40, help="background removal for pictures without alpha")
    s.add_argument("--only", choices=("card", "portrait", "hud"), help="make only one of the three")
    s.set_defaults(fn=cmd_art)

    s = sub.add_parser("check", help="validate a slot mod (paths, sizes, textures, names, art, voice)")
    s.add_argument("mod", help="the slot mod folder")
    s.add_argument("--game", help=game_help)
    s.add_argument("--mods-dir", help="the mods folder whose enabled mods are compared (default: the mod's parent)")
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("recolor-fx", aliases=["recolour-fx"], help="recolour the slot's effects to one hue")
    s.add_argument("--mod", required=True)
    s.add_argument("--hue", type=float, required=True, help="target hue in degrees (0 red, 60 yellow, 120 green, "
                   "200 cyan, 240 blue, 280 purple, 326 pink)")
    s.add_argument("--game", help=game_help)
    s.add_argument("--slot", help="slot code when slot.toml has several")
    s.add_argument("--saturation", type=float, default=1.0, help="saturation multiplier (default 1)")
    s.add_argument("--source", choices=("base", "mod"), default="base",
                   help="recolour the base character's original effects (default; repeatable) or the mod's "
                        "current files in place")
    s.add_argument("--keep-earthy", action=argparse.BooleanOptionalAction, default=True,
                   help="leave dust / rock browns alone (default on)")
    s.add_argument("--aura-scale", type=float, default=1.0, help="scale the aura effects (BAR) for a smaller / "
                   "bigger character (default 1)")
    s.add_argument("--move", type=_moves, help="only the effects of this move (an id from `moves list`, or several "
                   "with commas); starts from the mod's current files")
    s.add_argument("--only", action="store_true", help="with --move: not its air / Aura Spark versions")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_recolor)

    s = sub.add_parser("moves", help="list a slot's moves, change their speed, damage or animation")
    ms = s.add_subparsers(dest="action", required=True)
    for act, text in (("list", "the moves with their input, start-up, hits, damage and voice"),
                      ("speed", "make a move faster or slower"), ("damage", "more or less damage"),
                      ("animation", "give a move the animation of another move, also another character's"),
                      ("reset", "the base character's moves and effects again")):
        p = ms.add_parser(act, help=text, description=text[0].upper() + text[1:] + ".")
        p.add_argument("--mod", required=True, help="the slot mod folder")
        p.add_argument("--slot", help="slot code when slot.toml has several")
        p.set_defaults(fn=cmd_moves)
        if act in ("speed", "damage", "animation"):
            p.add_argument("--move", type=_moves, required=True, help="id from `moves list` (several with commas)")
            p.add_argument("--only", action="store_true", help="just this id, not its air / Aura Spark versions")
        if act != "list":
            p.add_argument("--dry-run", action="store_true", help="show what would change, write nothing")
        if act == "list":
            p.add_argument("--strings", action="store_true", help="also the rush / smash strings")
            p.add_argument("--all", action="store_true", help="every record of the moveset")
        elif act == "speed":
            p.add_argument("--rate", type=float, help="multiply the speed: 1.2 = 20%% faster, 0.8 = slower")
            p.add_argument("--startup", type=int, help="ticks (60 per second) until the first hit or shot; only the "
                           "part before it changes")
            p.add_argument("--from", dest="first", type=int, default=0, help="with --rate: first motion frame")
            p.add_argument("--to", dest="last", type=int, help="with --rate: stop before this motion frame")
        elif act == "damage":
            p.add_argument("--scale", type=float, required=True, help="1.2 = 20%% more")
        elif act == "animation":
            p.add_argument("--game", help=game_help)
            p.add_argument("--from", dest="source", required=True, metavar="CODE:MOVE",
                           help="whose animation: PIC:0x460 = Piccolo's move 0x460, SELF:0x460 = the slot's own")
            p.add_argument("--active", type=int, help="motion frame on which the hit / shot happens (default: as in "
                           "the move it comes from)")
            p.add_argument("--keep-speed", action="store_true", help="keep this move's own playback speed")
        elif act == "reset":
            p.add_argument("--game", help=game_help)

    s = sub.add_parser("voice", help="list, export, replace or add voice lines")
    vs = s.add_subparsers(dest="action", required=True)
    for act, text in (("list", "the voice cues and the moves that play them"),
                      ("export", "write the lines as WAV files, to listen to"),
                      ("set", "replace what a voice cue says"),
                      ("add", "a new line, played by one move"),
                      ("reset", "the base character's voice again")):
        p = vs.add_parser(act, help=text, description=text[0].upper() + text[1:] + ".")
        p.add_argument("--mod", required=True, help="the slot mod folder")
        p.add_argument("--slot", help="slot code when slot.toml has several")
        p.set_defaults(fn=cmd_voice)
        if act == "export":
            p.add_argument("--out", required=True, help="folder for the WAV files")
            p.add_argument("--cue", type=int, help="only this cue")
            p.add_argument("--lang", choices=("US", "JP", "us", "jp"), help="only this bank")
        if act == "reset":
            p.add_argument("--game", help=game_help)
            p.add_argument("--dry-run", action="store_true")
        if act in ("set", "add"):
            if act == "set":
                p.add_argument("--cue", type=int, required=True, help="cue id from `voice list`")
            else:
                p.add_argument("--move", type=_moves, required=True, help="id from `moves list`")
                p.add_argument("--only", action="store_true", help="just this id, not its air / Aura Spark versions")
                p.add_argument("--frame", type=int, help="motion frame on which it starts (default: where the old line "
                               "was)")
                p.add_argument("--keep-shout", action="store_true", help="keep the move's own line too")
            p.add_argument("--wav", required=True, help="your WAV file, any rate, mono or stereo")
            p.add_argument("--wav-jp", help="another WAV for the Japanese bank (default: the same)")
            p.add_argument("--keep-level", action="store_true", help="don't match the loudness of the other lines")
            p.add_argument("--no-lips", dest="lips", action="store_false", help="leave the lip-sync keys alone")
            p.add_argument("--dry-run", action="store_true")

    s = sub.add_parser("fix-textures", help="move a hand-made slot's texture handles / set names to its own")
    s.add_argument("--mod", required=True)
    s.add_argument("--game", help=game_help)
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_fix_textures)

    s = sub.add_parser("hits", help="simulate the slot's rush / smash strings vs Goku and Krillin")
    s.add_argument("--mod", required=True)
    s.add_argument("--game", help=game_help)
    s.add_argument("--slot", help="slot code when slot.toml has several")
    s.add_argument("--dummies", default="GOK,KLL", help="standing dummies (GOK, KLL)")
    s.add_argument("--verbose", "-v", action="store_true", help="every string, not just the summary")
    s.add_argument("--json", help="also write the full results here")
    s.add_argument("--baseline", action=argparse.BooleanOptionalAction, default=True,
                   help="also simulate the base character's own moveset for comparison (default on)")
    s.set_defaults(fn=cmd_hits)

    from .model.cli import add_arguments as _import_model_args
    s = sub.add_parser("import-model", help="put a rigged model (.blend / .fbx) on the slot as its costume model",
                       description="Exports the model with Blender (background, the file is never saved), maps its "
                                   "bones, fits it onto the base character's skeleton, converts the materials to the "
                                   "game's toon shading and writes the costume .NUX + .AMB into the slot mod. "
                                   "See docs/MODEL_IMPORT.md.")
    _import_model_args(s)
    s.set_defaults(fn=cmd_import_model)

    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except KitError as e:
        print("ERROR: %s" % e)
        sys.exit(2)


if __name__ == "__main__":
    main()
