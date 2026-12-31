"""Unit tests for the sound profiles. Nothing here can make a sound: the player is always a fake."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

PLUGIN_DIR = Path(__file__).resolve().parent.parent
BIN_DIR = PLUGIN_DIR / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

import focusguard_sound as sound  # noqa: E402


class SoundCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.custom = self.tmp / "sounds"
        self.players = {"pw-play", "paplay"}
        self.popen = mock.Mock()
        self.run_ = mock.Mock(side_effect=FileNotFoundError)
        fake_subprocess = mock.Mock(
            Popen=self.popen, run=self.run_, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError
        )
        fake_shutil = mock.Mock(which=lambda name: f"/fake/{name}" if name in self.players else None)
        for name, value in (("subprocess", fake_subprocess), ("shutil", fake_shutil), ("CUSTOM_DIR", self.custom)):
            patcher = mock.patch.object(sound, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def add(self, profile: str, *files: str, info: object = None) -> Path:
        folder = self.custom / profile
        folder.mkdir(parents=True, exist_ok=True)
        for name in files:
            (folder / name).write_bytes(b"x")
        if info is not None:
            (folder / "profile.json").write_bytes(info if isinstance(info, bytes) else json.dumps(info).encode())
        return folder

    def custom_profiles(self) -> dict:
        return {p["id"]: p for p in sound.profiles() if p["custom"]}


class ProfileTests(SoundCase):
    def test_built_in_profiles_are_complete(self) -> None:
        found = sound.profiles()
        self.assertEqual([p["id"] for p in found], ["gentle", "airplane", "documentary", "military", "military-voice"])
        for profile in found:
            self.assertEqual(set(profile), {"id", "name", "description", "custom"})
            self.assertTrue(profile["name"] and profile["description"])
            self.assertFalse(profile["custom"])
            for event in sound.SOUNDS:
                path = sound.sound_path(event, profile["id"])
                self.assertEqual(path.parent, sound.SOUNDS_DIR / profile["id"], event)

    def test_built_in_files_are_real_audio_and_small(self) -> None:
        for event in sound.SOUNDS:
            with wave.open(str(sound.sound_path(event)), "rb") as f:
                self.assertLess(f.getnframes() / f.getframerate(), 5)
            for profile in ("airplane", "military", "military-voice"):
                data = sound.sound_path(event, profile).read_bytes()
                self.assertTrue(data.startswith(b"OggS") and b"vorbis" in data[:64], (profile, event))
        for profile in ("airplane", "military", "military-voice"):
            self.assertLess(sum(p.stat().st_size for p in (sound.SOUNDS_DIR / profile).iterdir()), 600_000, profile)

    def test_custom_profiles_are_listed_after_built_in_ones(self) -> None:
        self.add("rain", "break.wav", info={"name": " Rain\n on a tent ", "description": "Soft"})
        self.add("My sounds", "limit.flac")
        self.add("empty")
        self.add("other files", "song.wav", "break.mp3")
        self.add(".hidden", "break.wav")
        (self.custom / "file.wav").write_bytes(b"x")
        self.assertEqual([p["id"] for p in sound.profiles()], ["gentle", "airplane", "documentary", "military", "military-voice", "My sounds", "rain"])
        self.assertEqual(
            self.custom_profiles()["rain"],
            {"id": "rain", "name": "Rain on a tent", "description": "Soft", "custom": True},
        )
        self.assertEqual(self.custom_profiles()["My sounds"]["name"], "My sounds")

    def test_a_custom_profile_cannot_replace_a_built_in_one(self) -> None:
        self.add("gentle", "break.wav")
        self.add("airplane", "break.wav")
        self.assertEqual([(p["id"], p["custom"]) for p in sound.profiles()], [("gentle", False), ("airplane", False), ("documentary", False), ("military", False), ("military-voice", False)])
        self.assertEqual(sound.sound_path("break").parent, sound.SOUNDS_DIR / "gentle")

    def test_a_broken_profile_json_falls_back_to_the_folder_name(self) -> None:
        broken = {
            "syntax": b"{oops",
            "bytes": b"\xff\xfe\x00",
            "empty": b"",
            "list": b"[1]",
            "types": b'{"name": 5, "description": {"a": 1}}',
            "blank": b'{"name": "  "}',
            "nested": b"[" * 60000,
            "huge": b'{"name": "' + b"a" * 200000 + b'"}',
        }
        for name, data in broken.items():
            self.add(name, "break.wav", info=data)
        (self.add("folder", "break.wav") / "profile.json").mkdir()
        found = self.custom_profiles()
        self.assertEqual(set(found), set(broken) | {"folder"})
        for name, profile in found.items():
            self.assertEqual((profile["name"], profile["description"]), (name, ""))

    def test_odd_names_can_still_be_sent_as_json(self) -> None:
        self.add("long", "break.wav", info={"name": "n" * 500, "description": "d" * 500})
        self.add("half", "break.wav", info=b'{"name": "a\\ud800b"}')
        os.makedirs(os.fsencode(self.custom) + b"/bad\xff")
        (self.custom / os.fsdecode(b"bad\xff") / "break.wav").write_bytes(b"x")
        found = self.custom_profiles()
        self.assertEqual(set(found), {"long", "half"})
        self.assertEqual((len(found["long"]["name"]), len(found["long"]["description"])), (60, 200))
        self.assertEqual(found["half"]["name"], "ab")
        json.dumps(sound.profiles(), ensure_ascii=False).encode("utf-8")


class PlayTests(SoundCase):
    def played(self) -> str:
        return self.popen.call_args.args[0][-1]

    def test_plays_the_chosen_profile(self) -> None:
        self.assertTrue(sound.play("break"))
        self.assertEqual(self.played(), str(sound.SOUNDS_DIR / "gentle" / "break.wav"))
        self.assertTrue(sound.play("break", 40, "airplane"))
        self.assertEqual(
            self.popen.call_args.args[0],
            ["pw-play", "--volume", "0.40", str(sound.SOUNDS_DIR / "airplane" / "break.ogg")],
        )
        folder = self.add("mine", "warn.flac")
        self.assertTrue(sound.play("warn", profile="mine"))
        self.assertEqual(self.played(), str(folder / "warn.flac"))

    def test_missing_sound_or_profile_falls_back_to_gentle(self) -> None:
        self.add("mine", "warn.flac")
        for profile in ("mine", "gone", "", None, 5, ["gentle"], {}):
            self.assertTrue(sound.play("break", 60, profile), profile)
            self.assertEqual(self.played(), str(sound.SOUNDS_DIR / "gentle" / "break.wav"))

    def test_names_never_lead_out_of_the_sound_folders(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "break.wav").write_bytes(b"x")
        self.add("mine", "break.wav")
        for profile in ("../outside", str(outside), "mine/../../outside", "..", ".", "/", "mine/", "mine\0", "gentle/"):
            self.assertTrue(sound.play("break", 60, profile))
            self.assertEqual(self.played(), str(sound.SOUNDS_DIR / "gentle" / "break.wav"), profile)
        self.popen.reset_mock()
        for event in ("../break", "../gentle/break", str(outside / "break"), "break.wav", "profile", "", "\0", None, 1, []):
            self.assertFalse(sound.play(event, 60, "mine"), event)
        self.popen.assert_not_called()

    def test_volume_is_kept_in_range(self) -> None:
        for volume, level in ((0, "0.00"), (-5, "0.00"), (35, "0.35"), (250, "1.00"), ("50", "0.50"),
                              (None, "0.60"), ("loud", "0.60"), (float("nan"), "0.60"), (float("inf"), "0.60")):
            self.assertTrue(sound.play("warn", volume))
            self.assertEqual(self.popen.call_args.args[0][2], level, volume)

    def test_uses_the_second_player_when_the_first_is_missing_or_fails(self) -> None:
        self.popen.side_effect = [OSError, mock.DEFAULT]
        self.assertTrue(sound.play("limit", 50))
        self.assertEqual(self.popen.call_args.args[0][:2], ["paplay", "--volume=32768"])
        self.popen.reset_mock(side_effect=True)
        self.players.clear()
        self.assertFalse(sound.play("limit"))
        self.popen.assert_not_called()


class OutputTests(SoundCase):
    def use(self, default: str, sinks: object) -> None:
        replies = {"get-default-sink": default, "-f": sinks if isinstance(sinks, str) else json.dumps(sinks)}
        self.run_.side_effect = lambda cmd, **_: mock.Mock(stdout=(replies[cmd[1]] + "\n").encode())

    def test_names_the_output_in_use(self) -> None:
        speaker = {"name": "speaker", "description": "HD Audio Speaker", "active_port": "out", "ports": [{"name": "out"}],
                   "properties": {"node.nick": "Speaker"}}
        buds = {"name": "bluez.1", "description": "My Buds", "active_port": None, "ports": [], "properties": {}}
        jack = {"name": "analog", "description": "Analog", "active_port": "hp",
                "ports": [{"name": "spk", "description": "Speakers"}, {"name": "hp", "description": "Headphones"}]}
        sinks = [speaker, buds, jack]
        for current, output in (("speaker", ("speaker", "Speaker")), ("bluez.1", ("bluez.1", "My Buds")),
                                ("analog", ("analog hp", "Headphones"))):
            self.use(current, sinks)
            self.assertEqual(sound.current_output(), dict(zip(("id", "name"), output)))
        jack["active_port"] = "spk"
        self.use("analog", sinks)
        self.assertEqual(sound.current_output(), {"id": "analog spk", "name": "Speakers"})

    def test_an_unknown_output_uses_the_general_volume(self) -> None:
        settings = {"soundVolume": 60, "soundVolumes": {"a": {"name": "A", "volume": 20}}}
        self.use("a", [{"name": "a"}])
        self.assertEqual(sound.volume_now(settings), 20)
        for default, sinks in (("b", [{"name": "b"}]), ("b", [{"name": "a"}]), ("auto_null", [{"name": "auto_null"}]),
                               ("a", "{oops"), ("a", "null"), ("a", [5]), ("a", "[{}]"), ("", [])):
            self.use(default, sinks)
            self.assertEqual(sound.volume_now(settings), 60, (default, sinks))
        for error in (FileNotFoundError, subprocess.TimeoutExpired("pactl", 1), subprocess.CalledProcessError(1, "pactl")):
            self.run_.side_effect = error
            self.assertEqual(sound.volume_now(settings), 60, error)
        self.run_.reset_mock()
        self.assertEqual(sound.volume_now({"soundVolume": 60, "soundVolumes": {}}), 60)
        self.run_.assert_not_called()


if __name__ == "__main__":
    unittest.main()
