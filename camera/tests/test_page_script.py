"""The script of the web page really runs (Node): the click handlers of the measuring buttons are executed with a stand-in for
the server. The other page tests only look for strings, which does not find a script error such as a variable that is used
before it is initialized ("Cannot access 'b' before initialization" once broke all three measuring buttons)."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ambicam", "static", "index.html")
NODE = shutil.which("node")


def page() -> str:
    with open(STATIC, encoding="utf-8") as f:
        return f.read()


def run_node(code: str) -> str:
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "t.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
        proc = subprocess.run([NODE, path], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise AssertionError(f"Node: {proc.stderr.strip()[:800]}")
    return proc.stdout


@unittest.skipUnless(NODE, "Node.js nicht installiert")
class SyntaxTest(unittest.TestCase):
    def test_every_script_block_is_valid_javascript(self):
        blocks = re.findall(r"<script[^>]*>(.*?)</script>", page(), re.S)
        self.assertTrue(blocks)
        for i, block in enumerate(blocks):
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "b.js")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(block)
                proc = subprocess.run([NODE, "--check", path], capture_output=True, text=True, timeout=60)
            self.assertEqual(0, proc.returncode, f"block {i}: {proc.stderr[:500]}")


@unittest.skipUnless(NODE, "Node.js nicht installiert")
class MeasuringButtonsTest(unittest.TestCase):
    @staticmethod
    def handler_source() -> str:
        m = re.search(r"(const CAL_TEXT = .*?)\$\(\"#sides\"\)\.onclick", page(), re.S)
        assert m, "the click handler of the measuring buttons was not found in the page"
        return m.group(1)

    def run_buttons(self, responses: dict, cals=("black", "white", "camera-awb"), tv_host="192.168.1.77") -> list:
        code = f"""
const calls = [];
let status = {{config: {{tv_adb_host: {json.dumps(tv_host)}, colour_gains: [2.2, 1.4]}}}};
const say = (text, kind) => calls.push(["say", text, kind || ""]);
const setColourGains = (g) => calls.push(["gains", g]);
const responses = {json.dumps(responses)};
const api = async (url, body) => {{
  calls.push(["api", url, body || null]);
  const r = url === "/api/status" ? status : responses[body.what];
  if (r && r.__error) throw new Error(r.__error);
  return r;
}};
const buttons = {json.dumps(list(cals))}.map((cal) => ({{dataset: {{cal}}, disabled: false}}));
const document = {{querySelectorAll: () => buttons}};
{self.handler_source()}
(async () => {{
  for (const b of buttons) await b.onclick();
  calls.push(["disabled", buttons.map((b) => b.disabled)]);
  console.log(JSON.stringify(calls));
}})().catch((e) => {{ console.error(e.stack); process.exit(1); }});
"""
        return json.loads(run_node(code))

    BALANCE = {"rounds": 3, "converged": True, "red_to_green": 1.004, "blue_to_green": 0.996, "measured_at_us": 2000}
    RESPONSES = {
        "black": {"black_level_rgb": [1.0, 2.0, 3.0], "shown": True},
        "white": {"white_gains_rgb": [1.1, 1.1, 1.1], "shown": True},
        "camera-awb": {"colour_gains": [2.207, 1.444], "shown": True, "balance": BALANCE},
    }

    def messages(self, calls):
        return [c for c in calls if c[0] == "say"]

    def test_all_three_buttons_run_through_without_a_script_error(self):
        calls = self.run_buttons(self.RESPONSES)
        said = [c[1] for c in self.messages(calls)]
        self.assertTrue(any(t.startswith("Schwarzwert gemessen") for t in said), said)
        self.assertTrue(any(t.startswith("Weißabgleich gemessen") for t in said), said)
        self.assertTrue(any(t.startswith("Kamera-Weißabgleich gemessen") for t in said), said)
        self.assertEqual("ok", [c for c in self.messages(calls) if c[1].startswith("Kamera-Weißabgleich gemessen")][0][2])
        self.assertEqual(["disabled", [False, False, False]], calls[-1], "the buttons are released again")

    def test_the_camera_button_tells_how_the_balance_went_and_reads_back_the_gains(self):
        calls = self.run_buttons(self.RESPONSES, cals=("camera-awb",))
        text = [c[1] for c in self.messages(calls) if c[1].startswith("Kamera-Weißabgleich gemessen")][0]
        self.assertIn("[2.207,1.444]", text)
        self.assertIn("nur am Bildschirm gemessen", text)
        self.assertIn("3 Messungen", text)
        self.assertIn("Rot/Grün 1.004", text)
        self.assertIn("Blau/Grün 0.996", text)
        self.assertNotIn("noch nicht ganz neutral", text)
        self.assertIn(["gains", [2.2, 1.4]], calls)  # the fields show the new gains (read back from the status)
        self.assertIn(["api", "/api/status", None], calls)

    def test_one_round_is_singular_and_a_run_that_did_not_get_there_says_so(self):
        resp = dict(self.RESPONSES)
        resp["camera-awb"] = {"colour_gains": [8.0, 1.4], "shown": True,
                              "balance": {**self.BALANCE, "rounds": 1, "converged": False}}
        text = [c[1] for c in self.messages(self.run_buttons(resp, cals=("camera-awb",))) if "gemessen:" in c[1]][0]
        self.assertIn("1 Messung:", text)
        self.assertNotIn("1 Messungen", text)
        self.assertIn("noch nicht ganz neutral", text)

    def test_a_camera_without_balance_details_and_without_a_tv_address(self):
        resp = dict(self.RESPONSES)
        resp["camera-awb"] = {"colour_gains": [1.8, 1.6], "shown": False}   # no "balance"
        calls = self.run_buttons(resp, cals=("camera-awb",), tv_host="")
        said = [c for c in self.messages(calls)]
        self.assertTrue(any("messe …" in c[1] and "TV" not in c[1] for c in said), said)  # no "show the picture" text without TV
        final = [c for c in said if "gemessen:" in c[1]][0]
        self.assertNotIn("nur am Bildschirm", final[1])
        self.assertIn("ohne TV-Adresse", final[1])

    def test_an_error_of_the_server_is_shown_and_the_buttons_are_released(self):
        resp = dict(self.RESPONSES)
        resp["black"] = {"__error": "Erst die Bildschirmecken festlegen"}
        calls = self.run_buttons(resp, cals=("black",))
        err = [c for c in self.messages(calls) if c[2] == "err"]
        self.assertEqual("Erst die Bildschirmecken festlegen", err[0][1])
        self.assertEqual(["disabled", [False]], calls[-1])


@unittest.skipUnless(NODE, "Node.js nicht installiert")
class SettingsFormTest(unittest.TestCase):
    """Saving sends only what the user changed. Sending every field once wrote old values over a fresh colour calibration."""

    def run_form(self, steps: str) -> list:
        m = re.search(r"(const shownValue = \{\};.*?)\$\(\"#upsideDown\"\)\.onclick", page(), re.S)
        self.assertTrue(m, "the code of the settings form was not found in the page")
        code = f"""
const calls = [];
let server = {{exposure_us: 2000, saturation: 1.5, color_profile_enabled: false, smoothing_mode: "off", colour_gains: [2.0, 1.5],
              mqtt_password_set: true, enabled: true, camera_enabled: true}};
const say = (text) => calls.push(["say", text]);
const api = async (url, body) => {{
  if (url === "/api/status") return {{config: server}};
  calls.push(["save", body]);
  server = {{...server, ...body}};
  delete server.mqtt_password;  // the real server never tells it
  if (typeof body.colour_gains === "string") server.colour_gains = JSON.parse(body.colour_gains);
  return {{changed: Object.keys(body)}};
}};
const field = (name, type = "number", options = null) => ({{name, type, options, value: "", checked: false,
  add(o) {{ this.options.push(o); }}}});
function Option(text, value) {{ this.value = value; }}
const list = [field("exposure_us", "select-one", [{{value: "1000"}}, {{value: "2000"}}]), field("saturation"),
  field("color_profile_enabled", "checkbox"), field("smoothing_mode", "select-one", [{{value: "off"}}]), field("colour_gain_red"),
  field("colour_gain_blue"), field("mqtt_password", "password"), field("mqtt_password_clear", "checkbox"), field("", "button")];
const f = Object.fromEntries(list.filter((e) => e.name).map((e) => [e.name, e]));
const elements = Object.assign([...list], f);
const nodes = {{"#settings": {{elements}}, "#save": {{}}, "#enabled": {{}}, "#cameraEnabled": {{}}}};
const $ = (s) => nodes[s];
const document = {{activeElement: null, querySelectorAll: () => []}};
{m.group(1)}
(async () => {{
  fillForm(server);
  const save = () => nodes["#save"].onclick();
  {steps}
  console.log(JSON.stringify(calls));
}})().catch((e) => {{ console.error(e.stack); process.exit(1); }});
"""
        return json.loads(run_node(code))

    def saved(self, calls) -> list:
        return [c[1] for c in calls if c[0] == "save"]

    def test_only_the_changed_field_is_sent(self):
        self.assertEqual([{"exposure_us": "1000"}], self.saved(self.run_form('f.exposure_us.value = "1000"; await save();')))

    def test_a_calibration_meanwhile_is_not_overwritten(self):
        calls = self.run_form("""
  server = {...server, color_profile_enabled: true, saturation: 1};   // the calibration, the page does not know it yet
  f.exposure_us.value = "1000"; await save();
  calls.push(["shows", f.color_profile_enabled.checked, f.saturation.value, server.color_profile_enabled, server.saturation]);""")
        self.assertEqual([{"exposure_us": "1000"}], self.saved(calls))
        self.assertEqual(["shows", True, "1", True, 1], calls[-1])

    def test_untouched_fields_follow_the_server_and_edited_or_focused_ones_stay(self):
        calls = self.run_form("""
  f.saturation.value = "2"; document.activeElement = f.smoothing_mode;
  syncForm({...server, saturation: 1, exposure_us: 1234, smoothing_mode: "adaptive", color_profile_enabled: true});
  calls.push([f.saturation.value, f.exposure_us.value, f.exposure_us.options.length, f.smoothing_mode.value, f.color_profile_enabled.checked]);
  await save();""")
        self.assertEqual(["2", "1234", 3, "off", True], calls[0])
        self.assertEqual([{"saturation": "2"}], self.saved(calls))

    def test_nothing_changed_sends_nothing(self):
        self.assertEqual([["say", "Keine Änderung"]], self.run_form("await save();"))

    def test_both_white_balance_values_go_together(self):
        self.assertEqual([{"colour_gains": "[2.2,1.5]"}], self.saved(self.run_form('f.colour_gain_red.value = "2.2"; await save();')))

    def test_a_password_is_sent_once_and_the_field_is_emptied(self):
        calls = self.run_form('f.mqtt_password.value = "x"; await save(); calls.push(["pw", f.mqtt_password.value]); await save();')
        self.assertEqual([{"mqtt_password": "x"}], self.saved(calls))
        self.assertIn(["pw", ""], calls)


@unittest.skipUnless(NODE, "Node.js nicht installiert")
class EyeTuningTest(unittest.TestCase):
    """The panel for tuning by eye, with a slow stand-in for the server."""

    def run_panel(self, steps: str) -> dict:
        m = re.search(r"(let eye = \{active: false.*?)\$\(\"#clearLeds\"\)\.onclick", page(), re.S)
        self.assertTrue(m, "the code of the panel was not found in the page")
        code = f"""
const sent = []; let calibrationWasRunning = false;
const server = {{active: false, index: 0, colours: ["Gold", "Bernstein", "Weiß"].map((name) => ({{name, rgb: [1, 2, 3], green: 0, blue: 0}}))}};
const say = () => {{}}, rgbCss = () => "", sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const api = async (url, body) => {{
  sent.push({{...body}}); await sleep(5);
  if (body.action === "start") server.active = true;
  if (body.action === "save" || body.action === "cancel") server.active = false;
  if (body.action === "set") {{ server.index = body.index; const c = server.colours[body.index];
    if ("green" in body) c.green = body.green; if ("blue" in body) c.blue = body.blue; }}
  return JSON.parse(JSON.stringify(server));
}};
const nodes = {{}};
const $ = (s) => nodes[s] ??= {{hidden: true, value: "0", children: [], textContent: "",
  set innerHTML(v) {{ this.children = [...v.matchAll(/<button/g)].map(() => ({{setAttribute(k, x) {{ this[k] = x; }}}})); }}}};
{m.group(1)}
(async () => {{
  await $("#eyeStart").onclick();
  const move = (g) => {{ $("#eyeGreen").value = String(g); return $("#eyeGreen").oninput(); }};
  {steps}
  await sleep(60);
  console.log(JSON.stringify({{sent, colours: server.colours.map((c) => c.green), index: eye.index, slider: $("#eyeGreen").value,
    pressed: $("#eyeColours").children.map((b) => b["aria-pressed"]), hidden: $("#eyeBox").hidden}}));
}})().catch((e) => {{ console.error(e.stack); process.exit(1); }});
"""
        return json.loads(run_node(code))

    def test_a_quick_change_of_the_colour_loses_no_slider_value(self):
        r = self.run_panel("move(10); move(20); move(30); $('#eyeColours').children[1].onclick(); move(-40);")
        self.assertEqual([0.3, -0.4, 0], r["colours"])
        self.assertEqual((1, "-40", ["false", "true", "false"]), (r["index"], r["slider"], r["pressed"]))
        self.assertLess(len(r["sent"]), 6)  # not every position in between is sent

    def test_going_back_to_a_colour_shows_its_value(self):
        r = self.run_panel("await move(25); await $('#eyeColours').children[2].onclick(); await $('#eyeColours').children[0].onclick();")
        self.assertEqual((0, "25"), (r["index"], r["slider"]))

    def test_saving_sends_the_last_position_first_and_closes_the_panel(self):
        r = self.run_panel("move(15); move(50); $('#eyeSave').onclick();")
        self.assertEqual("save", r["sent"][-1]["action"])
        self.assertEqual(0.5, r["colours"][0])
        self.assertTrue(r["hidden"])


if __name__ == "__main__":
    unittest.main()
