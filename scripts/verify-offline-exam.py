"""Smoke-test one fictional exam on the workflow's disposable Android emulator."""

import json
import re
import shlex
import struct
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

PKG = "com.andrin.examcountdown"
TITLE = "CIProbeMathe"
LARGE_TITLE = "CIProbeBio"
LANDSCAPE_TITLE = LARGE_TITLE + "Plus"
COMPACT_TITLE_LABEL = "Titel der neuen Prüfung"
DUMP = "/sdcard/testcoldown-ci-window.xml"


def adb(*args, timeout=25):
    return subprocess.check_output(["adb", *args], text=True, timeout=timeout)


def tree():
    adb("shell", "uiautomator", "dump", DUMP)
    return ET.fromstring(adb("shell", "cat", DUMP))


def text_node(root, text):
    for node in root.iter("node"):
        if node.get("enabled", "true") != "true":
            continue
        if text in (node.get("text"), node.get("content-desc")):
            return node
    return None


def wait_for(get, description, seconds=35):
    end = time.monotonic() + seconds
    last = None
    last_error = None
    while time.monotonic() < end:
        try:
            last = tree()
            result = get(last)
            if result is not None:
                return result
        except (subprocess.SubprocessError, ET.ParseError) as error:
            # Android may be changing windows or starting the accessibility tree.
            last_error = error
        time.sleep(0.5)
    if last is not None:
        labels = {v for n in last.iter("node") for v in (n.get("text"), n.get("content-desc")) if v}
        print(f"Visible labels on the disposable emulator: {sorted(labels)}", flush=True)
    elif last_error is not None:
        print(f"Failed to read the window: {last_error}", flush=True)
    raise RuntimeError(f"Timed out waiting for {description}")


def tap(node):
    points = re.findall(r"\d+", node.get("bounds", ""))
    if len(points) != 4:
        raise RuntimeError("The Android control has no visible bounds")
    x0, y0, x1, y1 = map(int, points)
    if x1 <= x0 or y1 <= y0:
        raise RuntimeError("The Android control has empty bounds")
    adb("shell", "input", "tap", str((x0 + x1) // 2), str((y0 + y1) // 2))


def open_add_dialog():
    # First app launch can show the onboarding and release notes dialogs.
    def next_step(root):
        for label in ("Verstanden", "Später", "Neue Prüfung"):
            node = text_node(root, label)
            if node is not None:
                return label, node
        return None

    for _ in range(5):
        label, node = wait_for(next_step, "onboarding dismissal or the exam tab")
        if label == "Neue Prüfung":
            tap(node)
            return
        tap(node)
    raise RuntimeError("Could not reach the exam tab after dismissing first-run dialogs")


def visible_exam_input(root):
    fields = [n for n in root.iter("node") if n.get("class") == "android.widget.EditText"]
    # The add dialog shows subject, title and room, in that order.
    if len(fields) != 3 or not any(n.get("text") == "Speichern" for n in root.iter("node")):
        return None
    return fields[1]


def restart():
    adb("shell", "am", "force-stop", PKG)
    launch = adb("shell", "am", "start", "-W", "-n", f"{PKG}/.MainActivity", timeout=45)
    if "Status: ok" not in launch.splitlines():
        raise RuntimeError("Android did not restart the app")


def screenshot(path):
    with path.open("wb") as png:
        subprocess.run(["adb", "exec-out", "screencap", "-p"], stdout=png, check=True, timeout=20)


def bounds(node):
    values = tuple(map(int, re.findall(r"\d+", node.get("bounds", ""))))
    if len(values) != 4 or values[2] <= values[0] or values[3] <= values[1]:
        return None
    return values


def find_exam_by_scrolling(title, min_height=1, reverse=False):
    for _ in range(8):
        root = wait_for(lambda current: current, "the exam list while scrolling")
        found = text_node(root, title)
        title_bounds = bounds(found) if found is not None else None
        if title_bounds is not None and title_bounds[3] - title_bounds[1] >= min_height:
            return found
        containers = [
            box for node in root.iter("node")
            if node.get("package") == PKG and node.get("scrollable") == "true"
            if (box := bounds(node)) is not None and box[3] - box[1] > 90
        ]
        if not containers:
            raise RuntimeError("No vertical app list is available to look for the saved exam")
        x0, y0, x1, y1 = max(containers, key=lambda box: box[3] - box[1])
        middle = (x0 + x1) // 2
        height = y1 - y0
        start, end = y0 + height * 4 // 5, y0 + height // 5
        if reverse:
            start, end = end, start
        adb("shell", "input", "swipe", str(middle), str(start), str(middle), str(end), "450")
    raise RuntimeError(f"The fictional value {title} was not found after scrolling the view")


def editor_at_rotation(rotation):
    def read(root):
        if root.get("rotation") != str(rotation):
            return None
        return text_node(root, "Abbrechen")
    return read


def check_draft_across_rotation(output):
    adb("shell", "wm", "user-rotation", "lock", "1")
    wait_for(editor_at_rotation(1), "the unsaved editor after rotating to landscape")
    find_exam_by_scrolling(LARGE_TITLE, min_height=32)
    landscape = output / "testcoldown-draft-landscape.png"
    screenshot(landscape)
    width, height = struct.unpack(">II", landscape.read_bytes()[16:24])
    if width <= height:
        raise RuntimeError("Android reported landscape without a landscape-sized screenshot")

    def title_field(root):
        node = text_node(root, LARGE_TITLE)
        if node is not None and node.get("class") == "android.widget.EditText":
            return node
        return None

    # Prove the landscape field accepts edits with the actual software keyboard.
    adb("shell", "settings", "put", "secure", "show_ime_with_hard_keyboard", "1")
    tap(wait_for(title_field, "the landscape title field"))
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = adb("shell", "dumpsys", "input_method")
        if re.search(r"\bmInputShown=true\b", status):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("The Android software keyboard did not open in landscape.")
    adb("shell", "input", "keyevent", "KEYCODE_MOVE_END")
    adb("shell", "input", "text", "Plus")

    def editing_without_clipped_heading(root):
        if text_node(root, COMPACT_TITLE_LABEL) is None:
            return None
        node = text_node(root, LANDSCAPE_TITLE)
        box = bounds(node) if node is not None else None
        return node if box and box[3] - box[1] >= 32 else None

    wait_for(editing_without_clipped_heading, "the unobscured title field while the landscape keyboard is open")
    screenshot(output / "testcoldown-landscape-keyboard.png")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    find_exam_by_scrolling(LANDSCAPE_TITLE, min_height=32)

    wait_for(lambda root: text_node(root, COMPACT_TITLE_LABEL) if editor_at_rotation(1)(root) is not None else None,
             "the labelled compact field with the keyboard closed")
    screenshot(output / "testcoldown-landscape-edited.png")

    adb("shell", "wm", "user-rotation", "lock", "0")

    def restored(root):
        if editor_at_rotation(0)(root) is None:
            return None
        if not any(n.get("text") == "Neue Prüfung" for n in root.iter("node")):
            return None
        return text_node(root, LANDSCAPE_TITLE)

    wait_for(restored, "the portrait heading and edited fictional title after rotating back")
    screenshot(output / "testcoldown-draft-restored.png")
    print("The real landscape keyboard edited the draft at 200%; the new title survived rotation.")

    adb("shell", "wm", "user-rotation", "lock", "1")
    wait_for(editor_at_rotation(1), "the edited draft before saving in landscape")
    find_exam_by_scrolling(LANDSCAPE_TITLE, min_height=32)


def large_text_overview(root):
    exam = text_node(root, TITLE)
    add = text_node(root, "Neue Prüfung")
    if exam is None or add is None:
        return None
    boxes = [tuple(map(int, re.findall(r"\d+", node.get("bounds", "")))) for node in (exam, add)]
    if any(len(box) != 4 or box[2] <= box[0] or box[3] <= box[1] for box in boxes):
        return None
    (ex0, ey0, ex1, ey1), (ax0, ay0, ax1, ay1) = boxes
    if ex0 < ax1 and ax0 < ex1 and ey0 < ay1 and ay0 < ey1:
        return None
    return add



def check_saved_exam_hidden_by_search(output):
    adb("shell", "settings", "put", "system", "font_scale", "1.0")
    restart()
    wait_for(lambda root: text_node(root, "Neue Prüfung"), "the ordinary-size exam overview")
    find_exam_by_scrolling("Suchen", min_height=14)

    def edit_search_field(root):
        fields = [node for node in root.iter("node")
                  if node.get("class") == "android.widget.EditText" and bounds(node)]
        return fields[0] if len(fields) == 1 else None

    tap(wait_for(edit_search_field, "the exam search field"))
    search = "CIProbeNoMatch"
    adb("shell", "input", "text", search)
    wait_for(lambda root: text_node(root, search), "the active query that excludes the next new exam")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    wait_for(lambda root: text_node(root, "0 Prüfungen"), "the empty filtered results")
    tap(wait_for(lambda root: text_node(root, "Neue Prüfung"), "the add action while search is active"))
    tap(wait_for(visible_exam_input, "the title field for the filtered save"))
    fresh_title = "CIProbeFilter"
    adb("shell", "input", "text", fresh_title)
    wait_for(lambda root: text_node(root, fresh_title), "the fictional title under an active search")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    tap(wait_for(lambda root: text_node(root, "Speichern"), "the save action for the filtered exam"))

    def hidden_exam_notice(root):
        if text_node(root, fresh_title) is not None or text_node(root, "Abbrechen") is not None:
            return None
        return text_node(root, "Einblenden")

    reveal = wait_for(hidden_exam_notice, "an explicit filtered-save notice before removing any filter")
    screenshot(output / "testcoldown-filtered-save.png")
    tap(reveal)
    find_exam_by_scrolling("Nächste Prüfung", reverse=True)
    find_exam_by_scrolling(fresh_title)
    screenshot(output / "testcoldown-filtered-revealed.png")
    print("Saved a fictional exam while search excluded it, then used Einblenden to reveal it.")


def check_backup_preview_and_restore(output):
    # Only the disposable emulator receives this entirely fictional backup.
    # Pass no iCal URL so this test is independent of network access.
    name = "TestColdown-CI-Backup.json"
    title = "CIProbeBackupRestore"
    sample = output / name
    now = int(time.time() * 1000)
    exam = {
        "id": "fixture-restore-only",
        "title": title,
        "subject": "Mathematik",
        "startsAtEpochMillis": now + 86_400_000,
    }
    sample.write_text(json.dumps({
        "schemaVersion": 10,
        "exportedAtEpochMillis": now,
        "onboardingDone": True,
        "onboardingPromptSeen": True,
        "showSetupGuideCard": False,
        "exams": [exam, {**exam, "title": "CIProbeDuplicateBackup"}],
    }), encoding="utf-8")
    destination = f"/sdcard/Download/{name}"
    adb("push", str(sample), destination)
    adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", f"file://{destination}")

    def visible_label(root, *labels):
        for label in labels:
            for node in root.iter("node"):
                if node.get("class") == "android.widget.EditText" or node.get("enabled", "true") != "true":
                    continue
                if label in (node.get("text"), node.get("content-desc")) and bounds(node):
                    return node
        return None

    def document_picker(root):
        # Result can resume in Downloads or start in Recent after installation.
        if (node := visible_label(root, name)) is not None:
            return "file", node
        for item in root.iter("node"):
            pkg = item.get("package", "")
            if not pkg.endswith("documentsui") or not bounds(item):
                continue
            if item.get("content-desc") in ("Show roots", "Open navigation drawer", "Wurzeln anzeigen"):
                return "roots", item
        return None

    def preview():
        tap(wait_for(lambda root: visible_label(root, "Optionen", "Einstellungen"), "the settings tab"))
        settings_search = lambda root: next((
            node for node in root.iter("node")
            if node.get("class") == "android.widget.EditText" and bounds(node)
        ), None)
        if visible_label(tree(), "Sicherung importieren") is None:
            tap(wait_for(settings_search, "the settings search field"))
            # Search for a substring, so the EditText value cannot imitate the action label.
            adb("shell", "input", "text", "importieren")
            wait_for(lambda root: visible_label(root, "Sicherung importieren"), "the matching import action")
            adb("shell", "input", "keyevent", "KEYCODE_BACK")
        tap(wait_for(lambda root: visible_label(root, "Sicherung importieren"), "the backup import action"))
        role, node = wait_for(document_picker, "the backup fixture or Android's document sources")
        if role == "roots":
            tap(node)
            tap(wait_for(lambda root: visible_label(root, "Downloads", "Download"), "the Downloads source"))
            node = wait_for(lambda root: visible_label(root, name), "the fictional backup file in Downloads")
        tap(node)
        def preview_count(root):
            if visible_label(root, "Backup prüfen") is None:
                return None
            return visible_label(root, "Prüfungen: 1")
        wait_for(preview_count, "the backup preview with one deduplicated exam")

    # The previous test saved a third fictional exam. Verify this known state
    # again after closing the preview and restarting the app without restoring.
    restart()
    find_exam_by_scrolling(TITLE)
    preview()
    screenshot(output / "testcoldown-backup-preview.png")
    tap(wait_for(lambda root: visible_label(root, "Abbrechen"), "cancel the backup preview"))
    restart()
    find_exam_by_scrolling(TITLE)
    find_exam_by_scrolling("3 Prüfungen")
    print("Backup preview deduplicates the exam count and cancel leaves the original exams intact.")

    # Test the destructive choice at the maximum supported text size as well.
    adb("shell", "settings", "put", "system", "font_scale", "2.0")
    if adb("shell", "settings", "get", "system", "font_scale").strip() != "2.0":
        raise RuntimeError("The emulator did not accept the maximum text size for restore")
    restart()
    wait_for(lambda root: visible_label(root, "Neue Prüfung"), "the exam overview at 200%")
    preview()

    warning = "Vorhandene Einträge werden ersetzt."
    settings = "Einstellungen aus der Sicherung werden übernommen."

    def dialog_actions(root):
        keep = visible_label(root, "Abbrechen")
        replace = visible_label(root, "Wiederherstellen")
        caution = visible_label(root, warning)
        if not all(node is not None for node in (keep, replace, caution)):
            return None
        if bounds(caution)[3] - bounds(caution)[1] < 62:
            return None
        return replace

    wait_for(dialog_actions, "the pinned replacement warning and both choices at 200%")
    screenshot(output / "testcoldown-backup-preview-200pct.png")
    def footer_and_actions(root):
        detail = visible_label(root, settings)
        restore = dialog_actions(root)
        if detail is None or restore is None or bounds(detail)[3] - bounds(detail)[1] < 92:
            return None
        return restore

    for _ in range(3):
        root = tree()
        if footer_and_actions(root) is not None:
            break
        # The gap above the action buttons is outside the scrolling content.
        # Start inside the clipped detail row, not relative to the action buttons.
        below = visible_label(root, settings)
        if below is None:
            below = visible_label(root, "Änderungen am Stundenplan: 0")
        caution = visible_label(root, warning)
        if below is None or caution is None:
            raise AssertionError("No visible preview content to scroll at 200%.")
        l, t, r, b = bounds(below)
        _, _, _, fixed_bottom = bounds(caution)
        x, start = (l + r) // 2, max(t, b - 12)
        end = fixed_bottom + 36
        if start - end < 60:
            raise AssertionError(f"No usable preview scroll gesture: {start} to {end}.")
        print(f"Scrolling within the preview: x={x}, y={start} to {end} (detail bounds {l, t, r, b}).")
        adb("shell", "input", "swipe", str(x), str(start), str(x), str(end), "400")

    restore = wait_for(footer_and_actions, "the complete settings explanation after scrolling at 200%")
    screenshot(output / "testcoldown-backup-preview-200pct-scrolled.png")
    tap(restore)
    wait_for(lambda root: root if visible_label(root, "Backup prüfen") is None else None,
             "the restore confirmation to close")
    tap(wait_for(lambda root: visible_label(root, "Zurück"), "close settings and return to the exams"))
    find_exam_by_scrolling(title)
    restart()
    find_exam_by_scrolling(title)
    find_exam_by_scrolling("1 Prüfung")
    screenshot(output / "testcoldown-backup-restored.png")
    print("Explicit restore at 200% replaces the original exams with one deduplicated exam, persisted after restart.")


def check_encrypted_backup_roundtrip(output):
    # A fixture password is used only on the disposable, offline CI emulator.
    password, wrong_password = "CIOnlyBackup42", "WrongFixture42"
    extra_exam = "CIProbeAfterEncryptedExport"
    name_pattern = re.compile(r"examcountdown-backup-[0-9]+[.]ecbkp\Z")

    def label(root, *names, document=False):
        for node in root.iter("node"):
            if (not bounds(node) or node.get("enabled") == "false"
                    or node.get("class") == "android.widget.EditText"):
                continue
            if document and not node.get("package", "").endswith("documentsui"):
                continue
            if any(value in names for value in (node.get("text"), node.get("content-desc"))):
                return node
        return None

    def press(*names, document=False):
        tap(wait_for(lambda root: label(root, *names, document=document), " / ".join(names)))

    def settings_action(action, search):
        press("Optionen", "Einstellungen")
        if label(tree(), action) is None:
            def search_field(root):
                return next((n for n in root.iter("node")
                             if n.get("class") == "android.widget.EditText" and bounds(n)), None)
            tap(wait_for(search_field, "the settings search input"))
            adb("shell", "input", "text", search)
            wait_for(lambda root: text_node(root, search), "the settings search query")
            adb("shell", "input", "keyevent", "KEYCODE_BACK")
        press(action)

    def enter_fixture_password(value, previous=""):
        def field(root):
            return next((n for n in root.iter("node") if n.get("class") == "android.widget.EditText"
                         and n.get("password") == "true" and bounds(n)), None)
        tap(wait_for(field, "the masked fixture password field"))
        if previous:
            adb("shell", "input", "keyevent", "KEYCODE_MOVE_END", *(["KEYCODE_DEL"] * len(previous)))
        adb("shell", "input", "text", value)
        adb("shell", "input", "keyevent", "KEYCODE_BACK")

    def select_downloads():
        if label(tree(), "Downloads", "Download", document=True) is None:
            press("Show roots", "Open navigation drawer", "Wurzeln anzeigen", document=True)
        press("Downloads", "Download", document=True)

    adb("shell", "settings", "put", "system", "font_scale", "1.0")
    restart()
    find_exam_by_scrolling("1 Prüfung")
    settings_action("Sicherung exportieren", "exportieren")
    wait_for(lambda root: label(root, "Backup Export"), "the app's backup export dialog")
    enter_fixture_password(password)
    press("Exportieren")

    def proposed_name(root):
        for node in root.iter("node"):
            name = node.get("text", "")
            if node.get("package", "").endswith("documentsui") and name_pattern.fullmatch(name):
                return name
        return None

    proposed = wait_for(proposed_name, "the device's proposed encrypted backup filename")
    select_downloads()
    screenshot(output / "testcoldown-encrypted-save-destination.png")

    # Keep the external picker open while changing configuration. Return
    # to the app in landscape so its original activity cannot own the result.
    adb("shell", "wm", "user-rotation", "lock", "1")
    wait_for(lambda root: label(root, "Save", "SAVE", "Speichern", document=True)
             if root.get("rotation") == "1" else None, "the backup picker in landscape")
    screenshot(output / "testcoldown-encrypted-save-landscape.png")
    press("Save", "SAVE", "Speichern", document=True)
    wait_for(lambda root: root if root.get("rotation") == "1" and
             any(node.get("package") == PKG for node in root.iter("node")) else None,
             "the app receiving the backup destination in landscape")

    def exported_ciphertext(root):
        for node in root.iter("node"):
            message = node.get("text", "")
            if message.startswith("Backup fehlgeschlagen:"):
                raise AssertionError("Android reported a failed write for the fixture backup: " + message)
        # The document provider may amend the suggested extension or choose a
        # standard storage folder. Read only this synthetic app-generated filename.
        files = set()
        for folder in ("/sdcard/Download", "/sdcard/Documents"):
            try:
                matches = adb("shell", "find", folder, "-maxdepth", "3", "-type", "f",
                              "-name", "'examcountdown-backup-*'").splitlines()
            except subprocess.CalledProcessError:
                continue
            for candidate in matches:
                filename = Path(candidate).name
                if filename in (proposed, proposed + ".json") and candidate.startswith(folder + "/"):
                    files.add(candidate)
        if len(files) > 1:
            raise AssertionError("The fixture export appeared at more than one storage path.")
        if not files:
            return None
        filename = files.pop()
        try:
            contents = adb("shell", "cat", shlex.quote(filename)).strip()
        except subprocess.CalledProcessError:
            return None
        return (Path(filename).name, contents) if contents else None

    name, payload = wait_for(exported_ciphertext, "the app's encrypted fixture in local document storage")
    if not payload.startswith("ECBKP1:") or "CIProbeBackupRestore" in payload:
        raise AssertionError("The app did not create a ciphertext-only fixture archive.")
    if name != proposed:
        raise AssertionError("Android changed the fixture's .ecbkp filename to " + name)
    print("Android saved a ciphertext-only fixture as .ecbkp after rotation in the file picker.")

    adb("shell", "wm", "user-rotation", "lock", "0")
    # Android can recreate the activity and return to the exam list here.
    # Start from a known screen while retaining the exported document.
    restart()
    wait_for(lambda root: label(root, "Prüfungen") if root.get("rotation") == "0" else None,
             "exam list again in portrait")
    open_add_dialog()
    tap(wait_for(visible_exam_input, "the title of a new post-backup fixture exam"))
    adb("shell", "input", "text", extra_exam)
    wait_for(lambda root: text_node(root, extra_exam), "the exam entered after exporting")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    press("Speichern")
    find_exam_by_scrolling(extra_exam)

    restart()
    find_exam_by_scrolling("2 Prüfungen")
    settings_action("Sicherung importieren", "importieren")
    document_file = lambda root: label(root, name, proposed, document=True)
    if document_file(tree()) is None:
        select_downloads()
    tap(wait_for(document_file, "the encrypted backup produced by the app"))

    wait_for(lambda root: label(root, "Backup öffnen"), "the password prompt for the encrypted file")
    enter_fixture_password(wrong_password)
    press("Vorschau anzeigen")
    fail = "Backup konnte nicht entschlüsselt werden. Prüfe das Passwort."
    wait_for(lambda root: label(root, fail), "a rejected wrong fixture password without restore")
    screenshot(output / "testcoldown-encrypted-password-rejected.png")
    enter_fixture_password(password, previous=wrong_password)
    press("Vorschau anzeigen")
    def encrypted_preview(root):
        # A present accessibility leaf may be falsey as an ElementTree node.
        if label(root, "Backup prüfen") is None:
            return None
        return label(root, "Prüfungen: 1")

    wait_for(encrypted_preview, "the encrypted snapshot preview after retrying the password")
    screenshot(output / "testcoldown-encrypted-preview.png")
    press("Wiederherstellen")
    wait_for(lambda root: root if label(root, "Backup prüfen") is None else None,
             "the encrypted restore confirmation to close")
    press("Zurück")
    restart()
    find_exam_by_scrolling("CIProbeBackupRestore")
    find_exam_by_scrolling("1 Prüfung")
    if text_node(tree(), extra_exam) is not None:
        raise AssertionError("The later exam was unexpectedly kept by the fixture restore.")
    screenshot(output / "testcoldown-encrypted-restored.png")
    print("App-exported encrypted backup: wrong password rejected, correct retry previewed, explicit restore persisted.")



def check_grade_average_copy(output):
    def grades_tab(root):
        return next((node for title in ("Noten", "Notenrechner")
                     if (node := text_node(root, title)) is not None), None)

    def open_grade_editor():
        tap(wait_for(grades_tab, "the grade calculator tab"))
        find_exam_by_scrolling("Noten berechnen")
        find_exam_by_scrolling("Note")

    def empty_grade_field(root):
        return next((node for node in root.iter("node")
                     if node.get("package") == PKG
                     and node.get("class") == "android.widget.EditText"
                     and node.get("text") in (None, "", "Note", "z. B. 5.25")
                     and (box := bounds(node)) is not None
                     and box[3] - box[1] >= 24), None)

    open_grade_editor()
    tap(wait_for(empty_grade_field, "the first editable grade at 200% text"))
    near_four = "3.9999999999999999"
    adb("shell", "input", "text", near_four)
    wait_for(lambda root: text_node(root, near_four), "the typed synthetic grade below four")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    find_exam_by_scrolling("Gerundet 4,00 · ungerundet unter 4,0", min_height=30)
    if text_node(tree(), "Bestanden · ab Note 4.0") is not None:
        raise AssertionError("The calculator must not declare a promotion result.")
    screenshot(output / "testcoldown-grade-rounded-200pct.png")
    print("At 200% text, the calculator shows what the rounded 4.00 means.", flush=True)

    # Start the second scenario in an independent calculator session. Never
    # try to clear or move the cursor in a horizontally clipped decimal.
    restart()
    open_grade_editor()
    if text_node(tree(), near_four) is not None:
        raise AssertionError("The grade calculator did not start a fresh session.")
    tap(wait_for(empty_grade_field, "a fresh empty grade at 200% text"))
    above_six = "6.0000000000000001"
    adb("shell", "input", "text", above_six)
    wait_for(lambda root: text_node(root, above_six), "the typed synthetic grade above six")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    # Verify the resulting average is withheld, not merely a change of colour.
    find_exam_by_scrolling(
        "Korrigiere die markierten Notenzeilen, damit alle Noten in den Schnitt einfliessen.",
        min_height=30,
    )
    if text_node(tree(), "6,00") is not None:
        raise AssertionError("The invalid grade was rounded to six and counted in the average.")
    screenshot(output / "testcoldown-grade-range-200pct.png")
    print("At 200% text, a grade above six is rejected rather than rounded and counted.")


def main():
    output = Path(sys.argv[1])
    output.mkdir(parents=True, exist_ok=True)
    open_add_dialog()
    tap(wait_for(visible_exam_input, "the three add-exam fields"))
    adb("shell", "input", "text", TITLE)
    wait_for(lambda x: text_node(x, TITLE), "the typed fictional exam title")
    # On the pinned portrait emulator the IME covers the bottom of the dialog.
    # Accessibility can still report the obscured Save button's previous bounds.
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    tap(wait_for(lambda x: text_node(x, "Speichern"), "the enabled Save action after closing the keyboard"))
    wait_for(lambda x: text_node(x, TITLE), "the fictional exam after saving")
    time.sleep(1)

    restart()
    wait_for(lambda x: text_node(x, TITLE), "the saved exam after restarting the app")
    screenshot(output / "testcoldown-offline-exam.png")
    print("Created a fictional exam offline and found it after a full app restart.")

    # This setting is scoped to the disposable API 34 emulator, not a personal device.
    adb("shell", "settings", "put", "system", "font_scale", "2.0")
    if adb("shell", "settings", "get", "system", "font_scale").strip() != "2.0":
        raise RuntimeError("The emulator did not accept the maximum text size")
    restart()
    add = wait_for(large_text_overview, "the saved exam and a usable Add action at maximum text size")
    screenshot(output / "testcoldown-max-text.png")
    tap(add)
    wait_for(
        lambda root: next((n for n in root.iter("node") if n.get("class") == "android.widget.EditText"), None),
        "an editable field in the Add dialog at maximum text size",
    )
    screenshot(output / "testcoldown-max-text-editor.png")
    print("Verified the same offline exam and opened the Add editor at Android 14's 200% text setting.")

    tap(wait_for(visible_exam_input, "the title field at maximum text size"))
    adb("shell", "input", "text", LARGE_TITLE)
    wait_for(lambda x: text_node(x, LARGE_TITLE), "the typed title at maximum text size")
    adb("shell", "input", "keyevent", "KEYCODE_BACK")
    check_draft_across_rotation(output)
    tap(wait_for(lambda x: text_node(x, "Speichern"), "the Save action in landscape at maximum text size"))
    wait_for(lambda x: text_node(x, "Neue Prüfung") if text_node(x, "Abbrechen") is None else None,
             "the landscape overview after saving")
    adb("shell", "wm", "user-rotation", "lock", "0")
    def overview_after_second_exam(root):
        if text_node(root, "Abbrechen") is not None:
            return None
        new_exam = text_node(root, LANDSCAPE_TITLE)
        return new_exam if new_exam is not None else text_node(root, TITLE)

    wait_for(overview_after_second_exam, "the overview after saving at maximum text size")
    restart()
    wait_for(overview_after_second_exam, "the overview after a second restart at maximum text size")
    find_exam_by_scrolling(LANDSCAPE_TITLE)
    screenshot(output / "testcoldown-max-text-persisted.png")
    print("Saved the landscape edit at 200% and found the exact title after restarting offline.")
    check_saved_exam_hidden_by_search(output)
    check_backup_preview_and_restore(output)
    check_encrypted_backup_roundtrip(output)
    check_grade_average_copy(output)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        output = Path(sys.argv[1])
        output.mkdir(parents=True, exist_ok=True)
        try:
            with (output / "failure-only.png").open("wb") as png:
                subprocess.run(["adb", "exec-out", "screencap", "-p"], stdout=png, check=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass
        raise
