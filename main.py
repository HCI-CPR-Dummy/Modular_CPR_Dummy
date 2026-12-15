"""CPR Manikin Trainer: timed instruction steps and chest compressions."""

import re
import statistics
import time
from collections import deque
from pathlib import Path

import serial
from nicegui import app, events, ui

# --------------------------------------------------
# ESP32 AND TEST SETTINGS
# --------------------------------------------------

PORT = "COM4"
BAUD_RATE = 115200

# True = simulated readings
# False = physical ESP32
TEST_MODE = False

TEST_DISCONNECTED_SECONDS = 3.0
TEST_CONNECTED_SCREEN_SECONDS = (
    3.0  # Only used if optional automatic start is re-enabled.
)
TEST_AUTO_START = False  # Keep torso dropdown and manual Start button active.
TEST_TORSO = "Small"  # Only used if TEST_AUTO_START is set to True.
TEST_SENSOR_SCREEN_SECONDS = 10.0  # Every sensor/feedback demonstration scene.

# TEST_MODE storyboard (each scene lasts TEST_SENSOR_SCREEN_SECONDS):
# Pulse: gray -> wrong -> green
# Optional AED button: remove clothes -> gray -> wrong -> green -> analysis -> shock
# Each compression set: gray -> hands -> depth -> slow -> fast -> green
# Standard non-sensor steps are 5 seconds longer; interlock/position remain unchanged.


TEST_READINGS = {
    "Potentiometer": 1650,
    "FSR1": 2850,
    "FSR2": 520,
}

TEST_RATE_BPM = 110

# Send error-sound state to the ESP32 over the same COM4 serial connection.
# 0 = stop; 1 = first DFPlayer track; 2 = second DFPlayer track.
# The Arduino sketch chooses root-track indexing (0x03) by default,
# matching the user's original working sketch.
# The ESP32 repeats errors until told to stop or change tracks.
# STEP:3 is a separate ONE-SHOT transition effect on updated firmware.
SOUND_HEARTBEAT_SECONDS = 0.75

# Error-screen demonstration while TEST_MODE is True.
# "demo" shows incorrect hand placement, shallow compressions,
# a slow rate, a fast rate, and then correct compressions.
# Or choose: "normal", "hands", "depth", "slow", "fast".
TEST_COMPRESSION_SCENARIO = "demo"
TEST_COMPRESSION_ERROR_SEGMENTS = (
    (19, TEST_RATE_BPM, "hands"),
    (19, TEST_RATE_BPM, "depth"),
    (12, 60, "slow"),
    (23, 140, "fast"),
)

# AED pad-placement demonstration (TEST_MODE only):
# First no pad, then one pad, then both pads detected.
TEST_AED_FIRST_PAD_SECONDS = TEST_SENSOR_SCREEN_SECONDS
TEST_AED_BOTH_PADS_SECONDS = TEST_SENSOR_SCREEN_SECONDS * 2
TEST_COMPRESSION_DEMO_SECONDS = TEST_SENSOR_SCREEN_SECONDS + sum(
    cycles * 60.0 / bpm for cycles, bpm, _ in TEST_COMPRESSION_ERROR_SEGMENTS
)

# --------------------------------------------------
# FUTURE CAROTID PULSE FINGER-PLACEMENT SENSOR
# --------------------------------------------------

PULSE_STEP = 1
PULSE_SENSOR_KEY = "PulseFSR"

# Readings below 500 indicate incorrect finger placement.
# A reading at or above the threshold indicates correct placement.
# None means NOT CONFIGURED: real training cannot advance past pulse check.
PULSE_FSR_THRESHOLD = 500
PULSE_CHECK_SECONDS = 5.0
PULSE_HOLD_SECONDS = PULSE_CHECK_SECONDS
PULSE_SENSOR_TIMEOUT_SECONDS = 0.8

# In test mode only: demonstrate the error screen first, then
# simulate placing fingers correctly and holding them for 5 seconds.
TEST_PULSE_WRONG_SECONDS = PULSE_CHECK_SECONDS
TEST_PULSE_WRONG_READING = 200
TEST_PULSE_CORRECT_READING = 3500
TEST_PULSE_THRESHOLD = 2500
PULSE_ERROR_IMAGE = "pulse_error_x.png"
# All error screens reuse the same red X image.
ERROR_X_IMAGE = PULSE_ERROR_IMAGE
CORRECT_CHECK_IMAGE = "green_checkmark.png"
NEUTRAL_STATUS_IMAGE = "grey_circle.png"


# --------------------------------------------------
# SENSOR THRESHOLDS
# --------------------------------------------------

FSR_THRESHOLDS = {
    "Small": {
        "top_min": 3100,
        "top_max": 3400,
        "bottom_min": 1800,
        "bottom_max": 2100,
    },
    "Big": {
        "top_min": 3800,
        "top_max": 4000,
        "bottom_min": 1700,
        "bottom_max": 1900,
    },
}

COMPRESSION_FSR_THRESHOLDS = {
    "Small": {
        "top_max": 3000,
        "bottom_max": 1000,
    },
    "Big": {
        "top_max": 3400,
        "bottom_max": 800,
    },
}

# Potentiometer calibration: 2 inches reads 2600-2700;
# an untouched chest reads 3600-3800. Lower ADC means deeper.

POT_TWO_INCH_ADC_MIN = 2600
POT_DEEP_ADC_MAX = 2700
POT_MIN_PRESS_DROP = 450
POT_RECOIL_TOLERANCE = 250
POT_MIN_REST_ADC = 3600
POT_MAX_REST_ADC = 3800
MIN_PRESS_INTERVAL = 0.30

# On the chest-compressions screen only, alternate real FSR1/FSR2 readings
# with the value 500. Both real and replacement values are treated as ordinary
# FSR measurements, including in the hand-placement feedback calculation.
# Potentiometer readings continue on EVERY line for accurate counting.
COMPRESSION_FSR_PLACEHOLDER = 500

TARGET_COMPRESSIONS = 30
MIN_RATE_BPM = 100
MAX_RATE_BPM = 120
RESCUE_BREATH_DURATION = 20.0  # +5 seconds; sensor-based steps are unchanged.

# FSR1 and FSR2 are temporarily used for AED pad-placement detection.
# These are separate from the torso-specific hand-compression thresholds.
AED_PAD_FSR_THRESHOLD = 1000  # BOTH readings must be STRICTLY > 1000
AED_PAD_SIGNIFICANT_CHANGE = 50
AED_PAD_FEEDBACK_GRACE_SECONDS = 4.0
PULSE_FEEDBACK_GRACE_SECONDS = PULSE_CHECK_SECONDS

AED_REMOVAL_STEP = 3  # Only entered from the AED side pathway.
AED_STEP = 4
INTERLOCK_STEP = 5
BODY_POSITION_STEP = 6
COMPRESSION_STEP = 7
RESCUE_BREATH_STEP = COMPRESSION_STEP + 1


# --------------------------------------------------
# MEDIA
# --------------------------------------------------

MEDIA_DIR = Path(__file__).resolve().parent / "media"
MEDIA_DIR.mkdir(exist_ok=True)

app.add_media_files(
    "/training_media",
    str(MEDIA_DIR),
)


# --------------------------------------------------
# TRAINING STEPS
# --------------------------------------------------

STEPS = [
    {
        "heading": "Check for Responsiveness",
        "instruction": "Gently shake the shoulders and ask if they are okay.",
        "video": "shake_shoulders.mp4",
        "placeholder": 'Gently shake their shoulders and ask: "Are you OK?"',
        "icon": "record_voice_over",
        "duration": 15.0,
    },
    {
        "heading": "Check for Pulse",
        "instruction": "Feel for a carotid pulse while watching for breathing.",
        "image": "check_pulse.jpg",
        "placeholder": "Feel for a carotid pulse using two fingers.",
        "icon": "favorite",
        "duration": PULSE_CHECK_SECONDS,
    },
    {
        "heading": "Check Breathing",
        "instruction": ("Tilt the head and check for normal breathing and a pulse."),
        "video": "listen_for_breathing.mp4",
        "placeholder": (
            "Continue assessing breathing and pulse " "without delaying CPR."
        ),
        "icon": "air",
        "duration": 15.0,
    },
    {
        "heading": "Remove Clothing",
        "instruction": "Expose the chest so AED pads can be placed directly on the skin.",
        "image": "remove_clothing.jpg",
        "placeholder": "Expose the chest before placing the AED pads.",
        "icon": "checkroom",
        "duration": 15.0,
    },
    {
        "heading": "Turn On AED and Place Pads",
        "instruction": "Turn on the AED and follow its voice prompts.",
        "image": "aed_pad_placement.png",
        "placeholder": (
            "Expose and dry the chest. Place one pad on the upper right "
            "and the other on the lower left, below the armpit."
        ),
        "icon": "monitor_heart",
        "duration": None,  # FSR-driven plus instructor-guided; no countdown.
    },
    {
        "heading": "Interlock Your Fingers",
        "instruction": "Place your other hand on top and interlock your fingers.",
        "image": "interlock_fingers.png",
        "placeholder": ("Place your second hand on top and interlock your fingers."),
        "icon": "pan_tool",
        "duration": 5.0,
    },
    {
        "heading": "Position Your Body",
        "instruction": (
            "Position your shoulders above your hands and lock your elbows."
        ),
        "video": "body_position.mp4",
        "placeholder": (
            "Keep your arms straight with shoulders " "directly over your hands."
        ),
        "icon": "accessibility_new",
        "duration": 10.0,
    },
]


# --------------------------------------------------
# ESP32 SENSOR READER
# --------------------------------------------------


class SensorReader:

    def __init__(self):
        self.connection = None
        self.buffer = b""
        self.test_started_at = time.monotonic()

        self.values = {
            "Potentiometer": None,
            "FSR1": None,
            "FSR2": None,
            PULSE_SENSOR_KEY: None,
        }

        self.samples = deque(maxlen=1000)
        self.last_reading = 0.0
        self.last_pulse_reading = 0.0
        self.next_attempt = 0.0
        self.connection_error = None
        self.last_sound_command = None
        self.last_sound_sent_at = 0.0
        self.last_sound_ack = None  # Acknowledgement from the updated ESP32 sketch.
        self.last_sound_ack_at = 0.0
        self.last_sound_error = None

    def play_step_sound(self):
        """One-shot DFPlayer track 0003, without disturbing sensor streaming.

        Requires the matching updated ESP32 sketch. TEST_MODE deliberately
        does not open COM4 so simulated training works without the manikin.
        """
        if TEST_MODE or self.connection is None:
            return
        try:
            self.connection.write(b"STEP:3\n")
            print("[DFPLAYER -> ESP32] STEP:3", flush=True)
        except (serial.SerialException, OSError) as exc:
            self.last_sound_error = str(exc)
            self.disconnect()

    def send_sound(self, sound_id):
        """Keep the ESP32's DFPlayer in sync via the same serial link."""
        if TEST_MODE or self.connection is None:
            return
        if sound_id not in (0, 1, 2):
            raise ValueError("sound_id must be 0, 1, or 2")

        now = time.monotonic()
        if (
            self.last_sound_command == sound_id
            and now - self.last_sound_sent_at < SOUND_HEARTBEAT_SECONDS
        ):
            return

        try:
            # ESP32 firmware interprets SOUND:0/1/2 as stop/general/BPM.
            changed = self.last_sound_command != sound_id
            self.connection.write(f"SOUND:{sound_id}\n".encode("ascii"))
            self.last_sound_command = sound_id
            self.last_sound_sent_at = now
            self.last_sound_error = None
            if changed:
                print(f"[DFPLAYER -> ESP32] SOUND:{sound_id}", flush=True)
        except (serial.SerialException, OSError) as exc:
            self.last_sound_error = str(exc)
            print(f"[DFPLAYER] Serial write failed: {exc}", flush=True)
            self.disconnect()

    @property
    def sound_diagnostic(self):
        if TEST_MODE:
            return "TEST MODE: DFPlayer commands are not sent."
        if self.connection is None:
            return "COM4 disconnected: no sound commands can be sent."
        sent = (
            f"SOUND:{self.last_sound_command}"
            if self.last_sound_command is not None
            else "none yet"
        )
        ack = (
            f"SOUND_ACK:{self.last_sound_ack}"
            if self.last_sound_ack is not None
            else "no ESP32 acknowledgement yet"
        )
        if self.last_sound_error:
            return f"Last command: {sent} | {ack} | ERROR: {self.last_sound_error}"
        return f"Last command: {sent} | ESP32: {ack}"

    @property
    def is_live(self):
        if TEST_MODE:
            return time.monotonic() - self.test_started_at >= TEST_DISCONNECTED_SECONDS

        return (
            self.connection is not None
            and self.last_reading > 0
            and time.monotonic() - self.last_reading < 3.0
        )

    @property
    def pulse_sensor_live(self):
        return (
            self.values[PULSE_SENSOR_KEY] is not None
            and self.last_pulse_reading > 0
            and time.monotonic() - self.last_pulse_reading
            <= PULSE_SENSOR_TIMEOUT_SECONDS
        )

    @property
    def status(self):
        if self.is_live:
            return "Manikin Status: Connected"

        return "Manikin Status: Not Connected"

    @property
    def connection_detail(self):
        if TEST_MODE:
            return ""

        if self.connection_error:
            return f"Could not open {PORT}: {self.connection_error}"

        if self.connection is None:
            return f"Looking for the ESP32 on {PORT}."

        if not self.is_live:
            return f"{PORT} is open, but no valid " "sensor readings have arrived."

        return ""

    def disconnect(self):
        if self.connection is not None:
            try:
                self.connection.close()
            except (serial.SerialException, OSError):
                pass

        self.connection = None
        self.buffer = b""
        self.samples.clear()
        self.last_reading = 0.0
        self.last_pulse_reading = 0.0
        self.last_sound_command = None
        self.last_sound_sent_at = 0.0
        self.last_sound_ack = None
        self.last_sound_ack_at = 0.0

        self.values = {
            "Potentiometer": None,
            "FSR1": None,
            "FSR2": None,
            PULSE_SENSOR_KEY: None,
        }

    def reconnect(self):
        self.disconnect()
        self.next_attempt = 0.0
        self.connection_error = None

    def parse_line(self, line):
        if line.startswith("STEP_ACK:3"):
            print("[ESP32 -> DFPLAYER] STEP_ACK:3", flush=True)
            return
        # The updated ESP32 confirms receipt of our sound commands.
        if line.startswith("SOUND_ACK:"):
            try:
                ack_id = int(line.split(":", 1)[1].strip())
                if ack_id in (0, 1, 2):
                    if ack_id != self.last_sound_ack:
                        print(f"[ESP32 -> DFPLAYER] SOUND_ACK:{ack_id}", flush=True)
                    self.last_sound_ack = ack_id
                    self.last_sound_ack_at = time.monotonic()
            except ValueError:
                pass
            return
        # Existing Arduino line (unchanged):
        # Potentiometer:1650 FSR1:2850 FSR2:520
        # Optional future addition (same line or its own line):
        # PulseFSR:3000

        matches = re.findall(
            r"(Potentiometer|FSR1|FSR2|PulseFSR):\s*(\d+)",
            line,
        )
        readings = {name: int(value) for name, value in matches}
        if not readings or any(not 0 <= value <= 4095 for value in readings.values()):
            return

        now = time.monotonic()
        regular_sensors = {"Potentiometer", "FSR1", "FSR2"}

        # Preserve the existing 3-sensor serial format, including
        # the sample stream used for the compression counter.
        if regular_sensors.issubset(readings):
            current = {k: readings[k] for k in regular_sensors}
            self.values.update(current)
            self.last_reading = now
            self.samples.append((now, current))

        # Future pulse FSR can be in the same line or sent separately.
        if PULSE_SENSOR_KEY in readings:
            self.values[PULSE_SENSOR_KEY] = readings[PULSE_SENSOR_KEY]
            self.last_pulse_reading = now

    def poll(self):
        if TEST_MODE:
            now = time.monotonic()

            self.values.update(TEST_READINGS)
            self.last_reading = now
            return

        now = time.monotonic()

        if self.connection is None:
            if now < self.next_attempt:
                return

            self.next_attempt = now + 3.0

            try:
                self.connection = serial.Serial(
                    PORT,
                    BAUD_RATE,
                    timeout=0,
                )

                self.buffer = b""
                self.connection_error = None
                # New USB-serial connections reset many ESP32 boards.
                # Force the latest sound state to be sent again.
                self.last_sound_command = None
                self.last_sound_sent_at = 0.0

            except (serial.SerialException, OSError) as exc:
                self.connection_error = str(exc)

            return

        try:
            available = min(
                self.connection.in_waiting,
                4096,
            )

            if available:
                self.buffer += self.connection.read(available)

                if len(self.buffer) > 16384:
                    self.buffer = b""
                    return

                while b"\n" in self.buffer:
                    line, self.buffer = self.buffer.split(b"\n", 1)

                    self.parse_line(
                        line.decode(
                            "utf-8",
                            errors="ignore",
                        )
                    )

        except (serial.SerialException, OSError) as exc:
            self.disconnect()
            self.connection_error = str(exc)
            self.next_attempt = time.monotonic() + 3.0


# --------------------------------------------------
# CHEST COMPRESSION DETECTION
# --------------------------------------------------


class CompressionTracker:
    """Detect down-and-release chest compression cycles."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.rest_adc = None
        self.rest_samples = []

        self.pressed = False
        self.press_started = None
        self.last_press_started = None

        self.min_adc = 4095
        self.top_peak = 0
        self.bottom_peak = 0
        self.top_at_two_inches = None
        self.bottom_at_two_inches = None

        self.count = 0
        self.deep_count = 0
        self.good_hand_count = 0
        # True only for the most recently COMPLETED compression (not accumulated).
        self.last_compression_correct = False

        self.intervals = deque(maxlen=5)
        self.bpm = None
        self.bpm_raw = None  # Unrounded rate for exact 100-120 BPM checks.

        self.message = "Release the chest fully to calibrate"
        self.detail = "Begin with the chest at its natural resting position."
        self.verdict = "waiting"

    def resume_after(self, paused_seconds):
        # Exclude paused time from the rate calculation.
        if self.last_press_started is not None:
            self.last_press_started += paused_seconds

        if self.press_started is not None:
            self.press_started += paused_seconds

    def sample(self, pot, top, bottom, now, torso):
        """Evaluate chest motion and hand placement using every supplied value."""
        if pot is None or top is None or bottom is None:
            return

        # ----------------------------------
        # Calibrate the resting position
        # ----------------------------------

        if self.rest_adc is None:
            if not POT_MIN_REST_ADC <= pot <= POT_MAX_REST_ADC:
                self.rest_samples.clear()
                self.message = "Release the chest fully to calibrate"
                self.detail = "Lift pressure off the chest before starting."
                self.verdict = "waiting"
                return

            self.rest_samples.append(pot)

            if len(self.rest_samples) >= 5:
                self.rest_adc = int(statistics.median(self.rest_samples))

                self.message = "Begin Compressions"
                self.detail = "Complete 30 compressions at " "100–120 per minute."
                self.verdict = "waiting"

            return

        press_trigger = self.rest_adc - POT_MIN_PRESS_DROP

        recoil_trigger = self.rest_adc - POT_RECOIL_TOLERANCE

        # ----------------------------------
        # Detect downward compression
        # ----------------------------------

        if not self.pressed:
            if pot <= press_trigger:

                if (
                    self.last_press_started is not None
                    and now - self.last_press_started < MIN_PRESS_INTERVAL
                ):
                    return

                self.pressed = True
                self.press_started = now

                self.min_adc = pot
                self.top_peak = top
                self.bottom_peak = bottom
                if POT_TWO_INCH_ADC_MIN <= pot <= POT_DEEP_ADC_MAX:
                    self.top_at_two_inches = top
                    self.bottom_at_two_inches = bottom
                else:
                    self.top_at_two_inches = None
                    self.bottom_at_two_inches = None

                # Determine compression rate.
                if self.last_press_started is not None:
                    interval = now - self.last_press_started

                    if 0.30 <= interval <= 2.0:
                        self.intervals.append(interval)

                        if len(self.intervals) >= 2:
                            self.bpm_raw = 60.0 / statistics.median(self.intervals)
                            self.bpm = round(self.bpm_raw, 1)

                self.last_press_started = now

        # ----------------------------------
        # Detect release and full recoil
        # ----------------------------------

        else:
            if pot < self.min_adc:
                self.min_adc = pot

            # Replacement 500 values are used exactly like actual FSR readings
            # when assessing hand placement during a compression.
            if POT_TWO_INCH_ADC_MIN <= pot <= POT_DEEP_ADC_MAX:
                self.top_at_two_inches = top
                self.bottom_at_two_inches = bottom
            self.top_peak = max(self.top_peak, top)
            self.bottom_peak = max(self.bottom_peak, bottom)

            if pot >= recoil_trigger and now - self.press_started >= 0.12:
                self.pressed = False
                self.count += 1

                # Check depth.
                depth_ok = self.min_adc <= POT_DEEP_ADC_MAX

                # Check hand position.
                if torso in COMPRESSION_FSR_THRESHOLDS:
                    top_for_hand = (
                        self.top_at_two_inches
                        if self.top_at_two_inches is not None
                        else self.top_peak
                    )
                    bottom_for_hand = (
                        self.bottom_at_two_inches
                        if self.bottom_at_two_inches is not None
                        else self.bottom_peak
                    )
                    hand_ok = compression_hand_placement_is_correct(
                        top_for_hand,
                        bottom_for_hand,
                        torso,
                    )
                else:
                    hand_ok = hand_placement_is_correct(
                        self.top_peak,
                        self.bottom_peak,
                        torso,
                    )

                if depth_ok:
                    self.deep_count += 1

                if hand_ok is True:
                    self.good_hand_count += 1
                self.last_compression_correct = depth_ok and hand_ok is True

                # ----------------------------------
                # Feedback priority
                # ----------------------------------

                if torso == "Small" and not depth_ok:
                    self.message = "Press Deeper"
                    self.detail = (
                        "Compression was too shallow. " "Aim for at least 2 inches."
                    )
                    self.verdict = "incorrect"

                elif hand_ok is not True:
                    if torso in COMPRESSION_FSR_THRESHOLDS:
                        self.message = "Move Hands Toward the Chest"
                        limits = COMPRESSION_FSR_THRESHOLDS[torso]
                        self.detail = (
                            f"At 2 inches, keep FSR1 below {limits['top_max']} and "
                            f"FSR2 below {limits['bottom_max']}."
                        )
                    else:
                        self.message = "Adjust Hand Placement"
                        self.detail = "Keep both hands centered " "over the chest."
                    self.verdict = "incorrect"

                elif not depth_ok:
                    self.message = "Press Deeper"
                    self.detail = (
                        "Compression was too shallow. " "Aim for at least 2 inches."
                    )
                    self.verdict = "incorrect"

                elif self.bpm_raw is not None and self.bpm_raw < MIN_RATE_BPM - 1e-6:
                    self.message = "Speed Up"
                    self.detail = "Aim for 100–120 compressions " "per minute."
                    self.verdict = "incorrect"

                elif self.bpm_raw is not None and self.bpm_raw > MAX_RATE_BPM + 1e-6:
                    self.message = "Slow Down"
                    self.detail = "Aim for 100–120 compressions " "per minute."
                    self.verdict = "incorrect"

                else:
                    self.message = "Good Compressions"
                    self.detail = "Maintain your pace, depth, " "and full chest recoil."

                    self.verdict = "correct" if self.bpm is not None else "waiting"

    def check_slow_rate(self, now):
        """Show a slow-rate warning if a new compression is overdue.

        The 0.05 s margin avoids showing a false slow warning between
        perfectly timed 100-BPM compressions due to timer/serial jitter.
        This replaces the previous incomplete-recoil warning branch.
        """
        if self.last_press_started is None:
            return
        elapsed = now - self.last_press_started
        if elapsed <= 60.0 / MIN_RATE_BPM + 0.05:
            return
        # Do not hide a known positioning or depth error with a rate warning.
        if self.message in (
            "Adjust Hand Placement",
            "Move Hands Toward the Chest",
            "Press Deeper",
        ):
            return
        self.bpm = round(min(self.bpm_raw or 1e6, 60.0 / elapsed), 1)
        self.message = "Speed Up"
        self.detail = "Aim for 100–120 compressions per minute."
        self.verdict = "incorrect"


# --------------------------------------------------
# HELPERS
# --------------------------------------------------


def torso_description(torso):
    if torso is None:
        return "Select your torso size."

    limits = FSR_THRESHOLDS[torso]

    foam = "with foam" if torso == "Big" else "without foam"

    return (
        f"{torso} torso ({foam}): "
        f"FSR1 {limits['top_min']}–{limits['top_max']}, "
        f"FSR2 {limits['bottom_min']}–{limits['bottom_max']}."
    )


def hand_placement_is_correct(top, bottom, torso):
    """Check both calibrated FSR ranges for the selected torso."""
    if torso not in FSR_THRESHOLDS or top is None or bottom is None:
        return None
    limits = FSR_THRESHOLDS[torso]
    return (
        limits["top_min"] <= top <= limits["top_max"]
        and limits["bottom_min"] <= bottom <= limits["bottom_max"]
    )


def compression_hand_placement_is_correct(top, bottom, torso):
    """Check compression-time readings for the selected torso."""
    if torso not in COMPRESSION_FSR_THRESHOLDS or top is None or bottom is None:
        return False
    limits = COMPRESSION_FSR_THRESHOLDS[torso]
    return top < limits["top_max"] and bottom < limits["bottom_max"]


def aed_pads_detected(fsr1, fsr2):
    """Temporary prototype check: BOTH pad contact readings must exceed 1000."""
    if fsr1 is None or fsr2 is None:
        return False
    return fsr1 > AED_PAD_FSR_THRESHOLD and fsr2 > AED_PAD_FSR_THRESHOLD


def simulated_compression(elapsed, torso, scenario=None):
    """Return test-only sensor readings for realistic error-screen demos."""

    limits = FSR_THRESHOLDS[torso]
    resting = 2700
    scenario = scenario or TEST_COMPRESSION_SCENARIO

    if scenario == "demo" and elapsed < TEST_SENSOR_SCREEN_SECONDS:
        if torso == "Small":
            top, bottom = 2500, 800
        elif torso == "Big":
            top, bottom = 3000, 700
        else:
            top = (limits["top_min"] + limits["top_max"]) // 2
            bottom = (limits["bottom_min"] + limits["bottom_max"]) // 2
        return {"Potentiometer": resting, "FSR1": top, "FSR2": bottom}

    if scenario == "demo":
        elapsed -= TEST_SENSOR_SCREEN_SECONDS
    elif elapsed < 1.0:
        return {"Potentiometer": resting, "FSR1": 0, "FSR2": 500}
    else:
        elapsed -= 1.0

    bpm = TEST_RATE_BPM

    if scenario == "demo":
        for cycles, segment_bpm, segment_mode in TEST_COMPRESSION_ERROR_SEGMENTS:
            duration = cycles * 60.0 / segment_bpm
            if elapsed < duration:
                scenario = segment_mode
                bpm = segment_bpm
                break
            elapsed -= duration
        else:
            bpm = TEST_RATE_BPM
            scenario = "normal"
    elif scenario == "slow":
        bpm = 80
    elif scenario == "fast":
        bpm = 140

    period = 60.0 / bpm
    phase = (elapsed % period) / period
    deepest = 2100 if scenario == "depth" else 1550

    if scenario == "fast" and phase < 0.25:
        pot = round(resting - (resting - deepest) * phase / 0.25)
    elif scenario == "fast" and phase < 0.65:
        pot = deepest
    elif scenario == "fast" and phase < 0.90:
        pot = round(deepest + (resting - deepest) * (phase - 0.65) / 0.25)
    elif phase < 0.40:
        pot = round(resting - (resting - deepest) * phase / 0.40)
    elif phase < 0.75:
        pot = round(deepest + (resting - deepest) * (phase - 0.40) / 0.35)
    else:
        pot = resting

    if torso == "Small":
        top, bottom = (3100, 1200) if scenario == "hands" else (2500, 800)
    elif torso == "Big":
        top, bottom = (3500, 900) if scenario == "hands" else (3000, 700)
    else:
        top = (
            limits["top_min"] - 500
            if scenario == "hands"
            else (limits["top_min"] + limits["top_max"]) // 2
        )
        bottom = (limits["bottom_min"] + limits["bottom_max"]) // 2
    return {
        "Potentiometer": pot,
        "FSR1": top if phase < 0.70 else 0,
        "FSR2": bottom,
    }


# --------------------------------------------------
# NICEGUI WEBSITE
# --------------------------------------------------


def index():
    ui.colors(
        primary="#171717",
        secondary="#5d6470",
        positive="#22874b",
        negative="#c73535",
    )

    ui.add_css("""
        body {
            background: #f5f6f7;
            color: #171717;
            font-family: Arial, sans-serif;
            text-align: center;
        }

        .prototype-card {
            background: white;
            border: 1px solid #e5e7eb;
            border-radius: 20px;
            box-shadow: 0 14px 50px rgba(0,0,0,.06);
        }

        .eyebrow {
            font-size: 14px;
            letter-spacing: .18em;
            font-weight: 600;
            color: #71717a;
            text-transform: uppercase;
        }

        .heading {
            font-size: clamp(36px, min(5vw, 7vh), 84px);
            line-height: 1.08;
            font-weight: 600;
            text-align: center;
        }

        .ready-heading {
            font-size: clamp(42px, min(6vw, 8vh), 96px);
        }

        .subhead {
            font-size: clamp(20px, min(2.5vw, 3.8vh), 36px);
            line-height: 1.4;
            color: #565b66;
            font-weight: 700;
            text-align: center;
        }

        .connection-status {
            padding: clamp(8px, 1.4vh, 12px) clamp(14px, 1.4vw, 24px);
            border-radius: 9999px;
            font-size: clamp(18px, min(1.8vw, 3.2vh), 28px);
            font-weight: 700;
        }

        .status-connected {
            background: #e8f5ec;
            color: #176b36;
        }

        .status-disconnected {
            background: #fceaea;
            color: #a52c2c;
        }

        .primary-action {
            min-height: clamp(52px, 9vh, 84px);
            border-radius: 12px;
            font-weight: 600;
            font-size: clamp(17px, min(1.8vw, 3.2vh), 24px);
        }

        .secondary-action {
            min-height: clamp(48px, 8vh, 72px);
            border-radius: 12px;
            font-weight: 700;
            font-size: clamp(16px, min(1.6vw, 2.8vh), 22px);
        }

        .sensor-value {
            font-size: clamp(24px, 4vh, 40px);
            font-weight: 800;
        }

        .video-placeholder {
            min-height: min(35vh, 300px);
            background: #f4f5f6;
            border-radius: 16px;
            border: 1px solid #e5e7eb;
        }

        .screen-shell {
            box-sizing: border-box;
            min-height: calc(100vh - 32px);
            padding: 0;
        }

        .screen-content {
            gap: clamp(8px, 1.8vh, 20px);
            zoom: 1.08;
        }

        .screen-shell > .screen-content {
            width: 90vw;
            max-width: none;
            height: min(90vh, calc(100vh - 68px));
        }

        .screen-card {
            flex: 1;
            min-height: 0;
            position: relative;
            gap: clamp(6px, 1vh, 12px);
            padding: clamp(10px, 2vh, 24px) clamp(20px, 3vw, 48px);
            justify-content: space-evenly;
        }

        .training-pause-control {
            position: absolute;
            bottom: clamp(8px, 1.5vh, 16px);
            left: clamp(10px, 1.5vw, 20px);
            z-index: 2;
        }

        .screen-content .training-pause-button {
            width: 56px;
            height: 56px;
            min-height: 56px;
            padding: 0;
            border: 1px solid #d1d5db;
            border-radius: 8px;
            background: #f3f4f6;
            color: #374151;
        }

        .screen-content .training-pause-button .q-icon {
            font-size: 28px !important;
        }

        .pause-shortcut {
            color: #565b66;
            font-size: 13px;
            line-height: 1.2;
            white-space: nowrap;
        }

        .screen-content .training-video {
            width: min(80vw, 74.67vh, 960px);
            height: auto;
            max-height: none;
            aspect-ratio: 16 / 9;
            object-fit: contain;
            align-self: center;
        }

        .screen-content .aed-video {
            width: min(100%, 53.33vh, 620px);
            height: auto;
            aspect-ratio: 16 / 9;
            object-fit: contain;
            align-self: center;
        }

        .screen-content .aed-layout {
            display: grid;
            grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr);
            align-items: center;
            gap: clamp(12px, 2vw, 24px);
            width: 100%;
        }

        .aed-instructions,
        .aed-controls {
            min-width: 0;
            gap: clamp(6px, 1vh, 12px);
        }

        .screen-content .aed-layout .q-icon {
            font-size: clamp(44px, 9vh, 72px) !important;
        }

        .aed-layout .subhead,
        .aed-layout .text-xl,
        .aed-layout .text-base {
            width: 100%;
        }

        .aed-pad-instruction {
            font-size: clamp(14px, 1.7vh, 18px);
            line-height: 1.3;
        }

        .aed-safety-note {
            font-size: clamp(12px, 1.5vh, 16px);
            line-height: 1.3;
        }

        .aed-pad-status {
            font-size: clamp(14px, 1.8vh, 18px);
            line-height: 1.3;
        }

        .screen-content .aed-layout .video-placeholder {
            min-height: min(24vh, 180px);
            padding: clamp(8px, 1.4vh, 16px);
            gap: clamp(6px, 1vh, 12px);
        }

        .screen-content .training-image {
            width: min(80vw, 52.65vh, 900px);
            aspect-ratio: 1404 / 1120;
            object-fit: contain;
        }

        .torso-select .q-field__native,
        .torso-select .q-field__label,
        .torso-select .q-field__input,
        .torso-select-options .q-item__label {
            font-size: clamp(15px, 1vw, 18px);
        }

        .torso-select .q-field__control {
            min-height: 56px;
        }

        .torso-select .q-field__native,
        .torso-select .q-field__native > span,
        .torso-select .q-field__input {
            line-height: 1.2;
        }

        .screen-content .torso-select {
            width: min(100%, 400px);
        }

        .torso-select-options .q-item {
            min-height: 44px;
        }

        .pulse-error-heading {
            font-size: clamp(36px, min(5vw, 8vh), 68px);
            font-weight: 600;
            line-height: 1.1;
            color: #111111;
        }

        .pulse-error-row {
            column-gap: clamp(45px, 4.5vw, 69px);
        }

        /* Slightly tighter spacing for the longer compression error headings. */
        .multi-error-row {
            column-gap: clamp(12px, 2.5vw, 38px);
            width: 100%;
        }

        .multi-error-row .pulse-error-heading {
            font-size: clamp(26px, min(4.2vw, 7vh), 64px);
        }

        .pulse-error-icon {
            width: clamp(44px, min(7vw, 12vh), 94px);
            height: clamp(44px, min(7vw, 12vh), 94px);
            object-fit: contain;
        }

        .pulse-fix {
            font-size: clamp(16px, min(2vw, 3vh), 24px);
            font-weight: 700;
            line-height: 1.35;
            color: #222222;
            text-align: center;
        }

        .screen-content .text-xs {
            font-size: clamp(12px, 1.5vh, 16px);
        }

        .screen-content .text-sm {
            font-size: clamp(14px, 1.8vh, 18px);
        }

        .screen-content .text-base {
            font-size: clamp(16px, 2.2vh, 20px);
        }

        .screen-content .text-lg {
            font-size: clamp(18px, 2.6vh, 24px);
        }

        .screen-content .text-xl {
            font-size: clamp(20px, 3vh, 28px);
        }

        .screen-content .q-btn .q-icon {
            font-size: clamp(20px, 3vh, 32px);
        }

        .screen-content .video-placeholder .q-icon {
            font-size: clamp(52px, 10vh, 90px) !important;
        }

        /* Training summary and instructor-controlled mistake review */
        .summary-heading {
            font-size: clamp(38px, min(5vw, 7vh), 76px);
            font-weight: 700;
            line-height: 1.12;
            text-align: center;
        }

        .summary-metric {
            font-size: clamp(23px, min(3vw, 4.5vh), 42px);
            font-weight: 700;
            line-height: 1.3;
            text-align: center;
        }

        .review-counter {
            font-size: clamp(16px, min(1.8vw, 3vh), 24px);
            font-weight: 700;
            color: #565b66;
            text-align: center;
        }

        .review-step-name {
            font-size: clamp(16px, min(2vw, 3vh), 24px);
            font-weight: 700;
            text-align: center;
            color: #565b66;
        }

        .review-media {
            width: min(80vw, 74.67vh, 960px);
            max-height: 40vh;
            object-fit: contain;
            align-self: center;
        }

        /* Layout tuned for a 1521 x 730 viewport, without browser zoom.
           The page may grow when diagnostics are opened or on smaller screens. */
        .nicegui-content {
            padding: 0 !important;
            gap: 0 !important;
        }

        .screen-shell {
            min-height: 100vh;
            min-height: 100dvh;
            padding: 10px clamp(12px, 2vw, 30px) !important;
            justify-content: center;
        }

        .screen-content {
            zoom: 1;
            gap: 6px;
            --feedback-icon: clamp(80px, 18vh, 154px);
            --media-height: clamp(180px, calc(100dvh - 330px), 580px);
        }

        .screen-shell > .screen-content {
            width: 100%;
            max-width: 1440px;
            height: auto;
            min-height: calc(100dvh - 20px);
        }

        .screen-card {
            flex: 1 0 auto;
            min-width: 0;
            padding: clamp(12px, 2vh, 24px) clamp(16px, 2.6vw, 42px) !important;
            gap: clamp(6px, 1.1vh, 12px);
            justify-content: center;
        }

        .heading,
        .pulse-error-heading,
        .multi-error-row .pulse-error-heading {
            font-size: clamp(30px, min(4.3vw, 7.8vh), 76px);
            font-weight: 700;
            line-height: 1.08;
            text-align: center;
            overflow-wrap: anywhere;
        }

        .ready-heading,
        .summary-heading {
            font-size: clamp(38px, min(5vw, 9vh), 90px);
        }

        .subhead {
            font-size: clamp(18px, min(2.5vw, 4.1vh), 38px);
            line-height: 1.18;
            max-width: 100%;
        }

        /* The two icons flank BOTH the heading and correction, just as in
           the reference image. This layout stays in place when feedback changes. */
        .feedback-header {
            display: grid !important;
            grid-template-columns: var(--feedback-icon) minmax(0, 1fr) var(--feedback-icon);
            grid-template-rows: auto auto;
            align-items: center;
            justify-items: center;
            column-gap: clamp(10px, 2vw, 30px) !important;
            row-gap: 6px !important;
            width: 100%;
            max-width: 1300px;
            min-width: 0;
            align-self: center;
            flex-shrink: 0;
        }

        .pulse-error-row {
            display: grid !important;
            grid-template-columns: var(--feedback-icon) minmax(0, 1fr) var(--feedback-icon);
            align-items: center;
            justify-items: center;
            column-gap: clamp(10px, 2vw, 30px) !important;
        }

        .feedback-header > .pulse-error-row {
            display: contents !important;
        }

        .feedback-header > .pulse-error-row > :first-child {
            grid-column: 1;
            grid-row: 1 / 3;
        }

        .feedback-header > .pulse-error-row > :nth-child(2) {
            grid-column: 2;
            grid-row: 1;
            align-self: end;
            min-width: 0;
        }

        .feedback-header > .pulse-error-row > :last-child {
            grid-column: 3;
            grid-row: 1 / 3;
        }

        .feedback-header > .subhead {
            grid-column: 2;
            grid-row: 2;
            align-self: start;
        }

        .feedback-header > .text-lg {
            grid-column: 2;
            grid-row: 3;
        }

        .pulse-error-icon,
        .pulse-error-row > .q-icon {
            width: var(--feedback-icon) !important;
            height: var(--feedback-icon) !important;
            font-size: var(--feedback-icon) !important;
            flex: 0 0 auto;
            object-fit: contain;
        }

        .pulse-error-icon .q-img__image,
        .training-image .q-img__image,
        .review-media .q-img__image {
            object-fit: contain !important;
        }

        .screen-training {
            justify-content: flex-start;
        }

        /* Actual media is contained, not cropped or stretched. */
        .screen-content .training-video,
        .screen-content .training-image,
        .screen-content .review-media {
            display: block;
            width: min(100%, calc(var(--media-height) * 1.777778), 1050px);
            height: var(--media-height);
            max-height: none;
            max-width: 100%;
            aspect-ratio: auto;
            flex-shrink: 0;
            object-fit: contain;
            align-self: center;
        }

        .screen-content .training-image {
            width: min(100%, calc(var(--media-height) * 1.253571), 900px);
        }

        .screen-content .video-placeholder {
            width: min(100%, calc(var(--media-height) * 1.777778), 1050px);
            min-height: var(--media-height);
            align-self: center;
            flex-shrink: 0;
        }

        .screen-training > .text-sm {
            line-height: 1.2;
            text-align: center;
        }

        /* Reserve a little extra height for the live pulse notice. */
        .training-step-1 {
            --media-height: clamp(160px, calc(100dvh - 355px), 555px);
        }

        /* Keep the pause button separate from the diagnostic expansion. */
        .training-footer {
            display: grid !important;
            grid-template-columns: minmax(118px, 1fr) minmax(0, 4fr) minmax(118px, 1fr);
            align-items: end;
            gap: 8px;
            margin-top: auto;
            flex-shrink: 0;
        }

        .training-footer > .sensor-diagnostics {
            grid-column: 2;
            grid-row: 1;
            align-self: start;
            min-width: 0;
        }

        .training-pause-control {
            position: static;
            grid-column: 1;
            grid-row: 1;
            justify-self: start;
        }

        .screen-content .training-pause-button {
            width: 48px;
            height: 48px;
            min-height: 48px;
        }

        .sensor-diagnostics .q-item {
            min-height: 44px;
        }

        /* AED retains all instructor controls, in a two-column layout. */
        .screen-content .aed-layout {
            grid-template-columns: minmax(0, 1.65fr) minmax(0, 1fr);
            gap: clamp(16px, 3vw, 44px);
            margin-block: auto;
            --feedback-icon: clamp(48px, 10vh, 90px);
        }

        .aed-instructions,
        .aed-controls {
            gap: 12px;
        }

        .aed-instructions .heading,
        .aed-instructions .pulse-error-heading,
        .aed-instructions .multi-error-row .pulse-error-heading {
            font-size: clamp(24px, min(3vw, 5.7vh), 54px);
        }

        .aed-instructions .subhead {
            font-size: clamp(16px, min(2vw, 3vh), 26px);
            line-height: 1.25;
        }

        .screen-content .aed-layout .pulse-error-row > .q-icon {
            font-size: var(--feedback-icon) !important;
        }

        .screen-content .aed-video {
            width: min(100%, calc(var(--media-height) * 1.777778), 780px);
            height: auto;
            aspect-ratio: 16 / 9;
        }

        .screen-content .aed-layout .video-placeholder {
            min-height: min(32vh, 250px);
        }

        .aed-pad-status {
            font-size: clamp(16px, 2.8vh, 22px);
        }

        /* Ready, paused and summary pages use the same centered rhythm. */
        .screen-ready,
        .screen-paused,
        .screen-summary {
            justify-content: center;
            gap: clamp(14px, 3vh, 32px);
        }

        .screen-ready > .primary-action,
        .screen-paused > .primary-action,
        .screen-paused > .secondary-action {
            width: min(100%, 540px);
            align-self: center;
        }

        .screen-content .torso-select {
            width: min(100%, 440px);
        }

        .summary-content {
            gap: clamp(12px, 2.8vh, 28px) !important;
        }

        .summary-actions {
            width: min(100%, 540px);
            max-width: none;
            gap: 10px !important;
        }

        .primary-action {
            min-height: clamp(44px, 7.5vh, 70px);
        }

        .secondary-action {
            min-height: clamp(42px, 7vh, 64px);
        }

        .screen-review {
            justify-content: flex-start;
            --media-height: clamp(160px, calc(100dvh - 330px), 580px);
        }

        .review-actions {
            display: grid !important;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            width: min(100%, 760px);
            max-width: none;
            gap: 12px !important;
            margin-top: auto;
        }

        @media (max-width: 850px) {
            .screen-content {
                --feedback-icon: clamp(44px, 12vw, 92px);
            }
            .feedback-header, .pulse-error-row {
                column-gap: 8px !important;
            }
            .heading, .pulse-error-heading, .multi-error-row .pulse-error-heading {
                font-size: clamp(22px, 5vw, 42px);
            }
            .screen-content .aed-layout {
                grid-template-columns: minmax(0, 1fr);
            }
            .training-footer {
                grid-template-columns: 105px minmax(0, 1fr);
            }
        }

        @media (max-width: 540px) {
            .screen-shell { padding: 8px !important; }
            .screen-card { padding: 12px !important; }
            .screen-content { --feedback-icon: 44px; }
            .screen-content .training-video,
            .screen-content .review-media {
                height: auto;
                aspect-ratio: 16 / 9;
            }
            .screen-content .training-image {
                height: auto;
                aspect-ratio: 1404 / 1120;
            }
            .review-actions {
                grid-template-columns: minmax(0, 1fr);
            }
            .training-footer {
                grid-template-columns: minmax(0, 1fr);
            }
            .training-footer > .sensor-diagnostics {
                grid-column: 1;
                grid-row: 1;
            }
            .training-pause-control {
                grid-row: 2;
            }
        }


        /* Keep pulse guidance/timer readable and CENTERED underneath the
           heading and instructions, rather than in the icon's grid column. */
        .screen-content .pulse-countdown {
            font-size: clamp(18px, 2vw, 28px) !important;
            font-weight: 700 !important;
            line-height: 1.3;
            text-align: center;
            width: 100%;
            max-width: 720px;
            justify-self: center;
            overflow-wrap: anywhere;
        }
        .feedback-header > .pulse-countdown {
            grid-column: 2;
            grid-row: 3;
        }
        /* During training, AED is in the SAME bottom control row as Pause:
           Pause at the left edge, AED at the right edge. */
        .aed-quick-button {
            min-width: 156px;
            min-height: 64px;
            padding: 0 20px;
            border-radius: 12px;
            background: #171717 !important;
            color: #fff !important;
            font-size: clamp(17px, 1.9vw, 22px) !important;
            font-weight: 700;
        }
        .screen-content .aed-quick-button .q-icon {
            font-size: 30px !important;
        }
        .training-footer > .aed-footer-control {
            grid-column: 3;
            grid-row: 1;
            justify-self: end;
            align-self: end;
        }
        /* Paused and Mistake Review have no training footer; anchor AED
           to the bottom-right of the same card instead. */
        .aed-corner-button {
            position: absolute !important;
            bottom: clamp(10px, 1.5vh, 18px);
            right: clamp(10px, 1.5vw, 20px);
            z-index: 4;
        }
        @media (max-width: 850px) {
            .training-footer {
                grid-template-columns: minmax(85px, 1fr) minmax(0, 3fr) minmax(156px, 1fr) !important;
                grid-template-rows: auto auto;
            }
            .training-footer > .sensor-diagnostics {
                grid-column: 1 / 4;
                grid-row: 1;
            }
            .training-footer > .training-pause-control {
                grid-column: 1;
                grid-row: 2;
            }
            .training-footer > .aed-footer-control {
                grid-column: 3;
                grid-row: 2;
            }
            .screen-review { padding-bottom: 78px !important; }
        }

        /* Second layout pass: based on the actual 1521 x 730 screenshots.
           Keep the large feedback header and adapt the media to the space
           left by the controls, even when live diagnostics are expanded. */
        .pulse-error-icon .q-img__image {
            transition: none !important;
            animation: none !important;
        }

        .screen-content .aed-image {
            width: min(100%, 780px);
            aspect-ratio: 2 / 1;
            max-width: 100%;
            align-self: center;
        }
        .aed-image .q-img__image {
            object-fit: contain !important;
        }

        @media (min-width: 1100px) and (min-height: 650px) {
            .screen-shell {
                padding: 8px 20px !important;
            }
            .screen-shell > .screen-content {
                max-width: 1480px;
                height: calc(100dvh - 16px);
                min-height: 0;
                gap: 4px;
                --feedback-icon: clamp(120px, 22vh, 190px);
                --media-height: clamp(200px, calc(100dvh - 285px), 600px);
            }
            .screen-content > .q-row,
            .screen-content > .nicegui-row {
                flex-shrink: 0;
            }
            .screen-card {
                flex: 1 1 0;
                min-height: 0;
                padding: 12px clamp(18px, 2vw, 36px) !important;
                gap: 6px;
                flex-wrap: nowrap;
            }
            .screen-card > :not(.training-video):not(.training-image):not(.review-media):not(.video-placeholder) {
                flex-shrink: 0;
            }
            .heading,
            .pulse-error-heading,
            .multi-error-row .pulse-error-heading {
                font-size: clamp(40px, min(4.3vw, 9vh), 88px);
                line-height: 1.06;
            }
            .subhead {
                font-size: clamp(20px, min(2.3vw, 4.3vh), 36px);
                line-height: 1.15;
            }
            .feedback-header {
                max-width: 1380px;
                column-gap: clamp(12px, 1.7vw, 28px) !important;
                row-gap: 4px !important;
                /* Stable heading and correction rows, regardless of feedback. */
                grid-template-rows: minmax(0, auto) minmax(0, auto);
            }
            .feedback-header > .subhead {
                color: #202124;
                max-width: 1000px;
            }
            .screen-content .training-video,
            .screen-content .training-image,
            .screen-content .review-media,
            .screen-content .screen-card > .video-placeholder {
                flex: 0 1 var(--media-height);
                min-height: 100px;
                height: var(--media-height);
                max-height: var(--media-height);
                width: min(100%, calc(var(--media-height) * 1.777778), 1100px);
                object-fit: contain;
                align-self: center;
            }
            .screen-content .training-image {
                width: min(100%, calc(var(--media-height) * 1.253571), 900px);
            }
            .training-step-1 {
                --media-height: clamp(180px, calc(100dvh - 310px), 575px);
            }
            .training-step-6 > .feedback-header .heading {
                font-size: clamp(36px, min(3.8vw, 8vh), 76px);
            }
            .training-step-6 > .text-sm,
            .training-step-7 > .text-sm {
                font-size: 13px;
                line-height: 1.15;
            }
            .training-footer {
                gap: 6px;
                align-items: end;
                grid-template-columns: minmax(118px, 1fr) minmax(0, 4fr) minmax(118px, 1fr);
            }
            .training-footer > .sensor-diagnostics {
                align-self: end;
            }
            .sensor-diagnostics .q-item {
                min-height: 36px;
                padding-block: 4px;
            }
            .sensor-diagnostics .q-expansion-item__content {
                max-height: min(25vh, 180px);
                overflow-y: auto;
            }
            .sensor-diagnostics .q-expansion-item__content .nicegui-column {
                gap: 4px !important;
                padding: 5px 10px !important;
            }
            .sensor-diagnostics .sensor-value {
                font-size: clamp(20px, 3.6vh, 30px);
            }
            .screen-content .training-pause-button {
                width: 46px;
                height: 46px;
                min-height: 46px;
            }
            .pause-shortcut {
                font-size: 12px;
            }

            /* The AED feedback header is full width, just like CPR feedback.
               The media and the original instructor controls sit below it. */
            .screen-content .aed-layout {
                grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr);
                grid-template-rows: auto minmax(0, 1fr);
                column-gap: 28px;
                row-gap: 10px;
                align-items: center;
                margin: 0;
                flex: 1 1 0;
                min-height: 0;
                --feedback-icon: clamp(120px, 22vh, 190px);
            }
            .aed-instructions {
                display: contents !important;
            }
            .aed-instructions > .feedback-header {
                grid-column: 1 / -1;
                grid-row: 1;
                justify-self: center;
            }
            .aed-instructions .heading,
            .aed-instructions .pulse-error-heading,
            .aed-instructions .multi-error-row .pulse-error-heading {
                font-size: clamp(40px, min(4.3vw, 9vh), 88px);
            }
            .aed-instructions .subhead {
                font-size: clamp(20px, min(2.3vw, 4.3vh), 36px);
                line-height: 1.15;
            }
            .aed-instructions > :not(.feedback-header) {
                grid-column: 1;
                grid-row: 2;
                justify-self: center;
                align-self: center;
                min-width: 0;
            }
            .screen-content .aed-layout .aed-image,
            .screen-content .aed-layout .aed-video {
                width: min(100%, 720px);
                height: min(46vh, 380px);
                max-height: 100%;
                object-fit: contain;
            }
            .screen-content .aed-layout .aed-demo-placeholder {
                min-height: min(34vh, 250px);
            }
            .screen-content .aed-layout .aed-instructions > .q-icon {
                font-size: clamp(96px, 18vh, 150px) !important;
            }
            .aed-controls {
                grid-column: 2;
                grid-row: 2;
                width: 100%;
                max-width: 540px;
                justify-self: center;
                gap: 14px;
            }
            .aed-pad-status {
                font-size: clamp(18px, 3vh, 25px);
            }
            .screen-ready, .screen-paused, .screen-summary {
                gap: 22px;
            }
            .ready-heading, .summary-heading {
                font-size: clamp(48px, 10vh, 94px);
            }
            .screen-ready > .primary-action,
            .screen-paused > .primary-action,
            .screen-paused > .secondary-action,
            .summary-actions {
                width: min(100%, 620px);
            }
            .screen-content .torso-select {
                width: min(100%, 510px);
            }
            .summary-content {
                gap: 20px !important;
            }
            .summary-metric {
                font-size: clamp(28px, 5vh, 44px);
            }
            .primary-action { min-height: 56px; }
            .secondary-action { min-height: 52px; }
            .screen-review {
                --feedback-icon: clamp(110px, 19vh, 175px);
                --media-height: clamp(180px, calc(100dvh - 315px), 570px);
            }
            .review-counter {
                font-size: 18px;
                line-height: 1.2;
            }
            .review-actions {
                width: min(100%, 820px);
                gap: 12px !important;
            }
            .review-actions .q-btn {
                min-height: 50px;
            }
        }

    """)

    reader = SensorReader()
    tracker = CompressionTracker()

    state = {
        "screen": "ready",
        "torso": None,  # The trainee must choose Small or Big in either mode.
        "step": 0,
        "deadline": None,
        "remaining": STEPS[0]["duration"],
        "paused_at": None,
        "sim_anchor": None,
        "completed_sets": 0,
        "compression_fsr_line_index": 0,
        "pulse_error": False,
        "pulse_correct": False,
        "pulse_hold_started": None,
        "pulse_sim_anchor": None,
        "pulse_notice": "Waiting for finger placement on the pulse sensor.",
        # One AED training stage containing pads, analysis, and optional shock.
        "aed_phase": "pads",  # pads | analysis | shock
        "aed_phase_since": None,
        "aed_pad_valid_since": None,
        "aed_pad_valid": False,
        "aed_sim_anchor": None,
        "aed_pad_baseline": None,
        "aed_pad_feedback_ready": False,
        # Session results are scoped to this one training run.
        "session_started_at": None,
        "paused_total": 0.0,
        "session_duration": 0.0,
        "mistakes": [],
        "review_mistakes": [],
        "review_mistake_signatures": set(),
        "active_errors": {},
        "review_index": 0,
        "test_scene_index": 0,
        "test_scene_started": None,
        "aed_active": False,
        "aed_return": None,
    }

    widgets = {}

    # DFPlayer Mini lives on the ESP32, not in the browser.
    # The ESP32 listens for SOUND:0/1/2 (error loops) and STEP:3 (one-shot).
    # Keep sending the current state periodically: if the PC crashes,
    # the ESP32 sketch's 3-second watchdog stops the audio.
    def sync_error_audio():
        """Send stop/general/BPM sound commands to the ESP32."""
        sound_id = 0
        if state["screen"] == "training" and reader.is_live and state["active_errors"]:
            titles = [
                entry[0].strip().casefold() for entry in state["active_errors"].values()
            ]
            sound_id = (
                2 if any(title in ("speed up", "slow down") for title in titles) else 1
            )
        reader.send_sound(sound_id)

    def record_error(context, heading, subtitle, correction):
        """Log each new occurrence while listing each review screen only once.

        Error states persist across Pause/Resume, and a repeated error after
        a corrected interval is counted again but not repeated in review.
        """
        signature = (heading, subtitle, correction)
        if state["active_errors"].get(context) == signature:
            return
        state["active_errors"][context] = signature
        # An AED demonstration launched from Mistake Review is not part of
        # the completed training run and must not alter its recorded results.
        interrupted = state.get("aed_return") or {}
        if state.get("aed_active") and interrupted.get("screen") == "review":
            sync_error_audio()
            return

        media_by_context = {
            "pulse": ("Check for Pulse", None, "check_pulse.jpg"),
            "aed": (
                "AED Pad Placement",
                "aed_pad_placement.mp4",
                "aed_pad_placement.webp",
            ),
            "compression": ("Chest Compressions", "chest_compressions.mp4", None),
        }
        step_name, video_name, image_name = media_by_context[context]
        mistake = {
            "step_name": step_name,
            "heading": heading,
            "subtitle": subtitle,
            "correction": correction,
            "video": video_name,
            "image": image_name,
            "at_seconds": (
                max(
                    0.0,
                    time.monotonic()
                    - state["session_started_at"]
                    - state["paused_total"],
                )
                if state["session_started_at"] is not None
                else 0.0
            ),
        }
        state["mistakes"].append(mistake)

        # Exactly one review page per unique error type, in first-seen order.
        review_signature = " ".join(heading.casefold().split())
        if review_signature not in state["review_mistake_signatures"]:
            state["review_mistake_signatures"].add(review_signature)
            state["review_mistakes"].append(mistake)
        sync_error_audio()

    def clear_error(context):
        if state["active_errors"].pop(context, None) is not None:
            sync_error_audio()

    def format_duration(seconds):
        rounded = max(0, int(round(seconds)))
        minutes, secs = divmod(rounded, 60)
        if minutes >= 60:
            hours, minutes = divmod(minutes, 60)
            return f"{hours:02d}:{minutes:02d}:{secs:02d}"
        return f"{minutes:02d}:{secs:02d}"

    def finish_training():
        if state["screen"] not in ("training", "paused"):
            return
        now = time.monotonic()
        if state["paused_at"] is not None:
            state["paused_total"] += max(0.0, now - state["paused_at"])
            state["paused_at"] = None
        started = state["session_started_at"]
        state["session_duration"] = (
            max(0.0, now - started - state["paused_total"])
            if started is not None
            else 0.0
        )
        state["screen"] = "summary"
        state["aed_active"] = False
        state["aed_return"] = None
        sync_error_audio()
        state["deadline"] = None
        state["review_index"] = 0
        draw_screen.refresh()

    def open_mistake_review():
        if state["screen"] != "summary":
            return
        # Rebuild unique review pages from the full event history to ensure
        # even older/repeated errors appear only once in Mistake Review.
        seen = set()
        state["review_mistakes"] = []
        for mistake in state["mistakes"]:
            key = " ".join(mistake["heading"].casefold().split())
            if key not in seen:
                seen.add(key)
                state["review_mistakes"].append(mistake)
        state["review_mistake_signatures"] = seen
        if not state["review_mistakes"]:
            ui.notify("No mistakes were recorded during this session.")
            return
        state["review_index"] = 0
        state["screen"] = "review"
        draw_screen.refresh()

    def back_to_summary():
        state["screen"] = "summary"
        draw_screen.refresh()

    def next_mistake():
        if state["screen"] != "review":
            return
        if state["review_index"] + 1 < len(state["review_mistakes"]):
            state["review_index"] += 1
            draw_screen.refresh()
        else:
            back_to_summary()

    def previous_mistake():
        if state["screen"] != "review":
            return
        if state["review_index"] > 0:
            state["review_index"] -= 1
            draw_screen.refresh()

    def make_error_aware_header(
        prefix, normal_heading, normal_instruction, initial_status="correct"
    ):
        """Dynamic feedback header: neutral grey, success green, or error red.

        Only changes the icons/text so the instructional video keeps playing.
        """
        icon_files = {
            "neutral": NEUTRAL_STATUS_IMAGE,
            "correct": CORRECT_CHECK_IMAGE,
            "error": ERROR_X_IMAGE,
        }
        icon_file = icon_files[initial_status]
        with ui.column().classes("w-full items-center text-center feedback-header"):
            with ui.row().classes(
                "w-full items-center justify-center "
                "pulse-error-row multi-error-row flex-nowrap"
            ):
                left_icon = ui.image("/training_media/" + icon_file).classes(
                    "pulse-error-icon"
                )
                heading = ui.label(normal_heading).classes("heading")
                right_icon = ui.image("/training_media/" + icon_file).classes(
                    "pulse-error-icon"
                )
            subtitle = ui.label(normal_instruction).classes(
                "subhead w-full text-center"
            )

        widgets[prefix + "_header"] = {
            "left_icon": left_icon,
            "right_icon": right_icon,
            "heading": heading,
            "subtitle": subtitle,
            "is_error": False,
            "displayed": (
                normal_heading,
                normal_instruction,
                "",
                False,
                initial_status,
            ),
        }

    def update_error_aware_header(
        prefix, heading, subtitle, correction="", status=None
    ):
        """Update feedback text/icons without recreating its video."""
        parts = widgets.get(prefix + "_header")
        if parts is None:
            return

        is_error = bool(correction)
        if is_error:
            status = "error"
        elif status is None:
            status = "correct"  # Preserve existing AED behavior.
        assert status in ("neutral", "correct", "error")

        desired = (heading, subtitle, correction, is_error, status)
        if is_error:
            record_error(prefix, heading, subtitle, correction)
        else:
            clear_error(prefix)
        if desired == parts["displayed"]:
            return

        parts["heading"].set_text(heading)
        parts["subtitle"].set_text(correction if is_error else subtitle)
        icon_source = {
            "error": ERROR_X_IMAGE,
            "correct": CORRECT_CHECK_IMAGE,
            "neutral": NEUTRAL_STATUS_IMAGE,
        }[status]
        for key in ("left_icon", "right_icon"):
            parts[key].set_source("/training_media/" + icon_source)

        if is_error != parts["is_error"]:
            parts["heading"].classes(
                add="pulse-error-heading" if is_error else "heading",
                remove="heading" if is_error else "pulse-error-heading",
            )
            parts["is_error"] = is_error
        parts["displayed"] = desired

    def make_neutral_heading(text, status="neutral"):
        """Static instructional heading with matching neutral/success icons."""
        image_name = (
            CORRECT_CHECK_IMAGE if status == "correct" else NEUTRAL_STATUS_IMAGE
        )
        with ui.row().classes(
            "w-full items-center justify-center "
            "pulse-error-row multi-error-row flex-nowrap"
        ):
            if (MEDIA_DIR / image_name).is_file():
                ui.image("/training_media/" + image_name).classes("pulse-error-icon")
            elif status == "correct":
                ui.icon("check_circle", color="positive", size="78px")
            else:
                ui.icon("circle", color="grey", size="78px")

            ui.label(text).classes("heading")

            if (MEDIA_DIR / image_name).is_file():
                ui.image("/training_media/" + image_name).classes("pulse-error-icon")
            elif status == "correct":
                ui.icon("check_circle", color="positive", size="78px")
            else:
                ui.icon("circle", color="grey", size="78px")

    # --------------------------------------------------
    # TORSO SELECTION
    # --------------------------------------------------

    def choose_torso(e):
        state["torso"] = e.value

        widgets["start"].set_enabled(reader.is_live and e.value is not None)

    # --------------------------------------------------
    # TRAINING NAVIGATION
    # --------------------------------------------------

    def enter_step(step, preserve_compression_tracker=False):
        # AED is an optional interrupt, never part of the normal CPR timeline.
        if step in (AED_REMOVAL_STEP, AED_STEP) and not state["aed_active"]:
            step = INTERLOCK_STEP
        if step == RESCUE_BREATH_STEP + 1:
            finish_training()
            return

        # A new step can legitimately introduce a new episode of an error.
        state["active_errors"].clear()
        state["step"] = step
        state["screen"] = "training"
        if TEST_MODE:
            state["test_scene_index"] = 0
            state["test_scene_started"] = time.monotonic()
        sync_error_audio()

        if step == AED_STEP:
            # Pad placement requires both FSRs to be > 1000. The remaining
            # analysis/shock screens require a human to follow AED prompts.
            state["remaining"] = 0.0
            state["deadline"] = None
            state["aed_phase"] = "pads"
            state["aed_pad_valid"] = False
            state["aed_sim_anchor"] = time.monotonic()
            state["aed_phase_since"] = state["aed_sim_anchor"]
            state["aed_pad_valid_since"] = None
            state["aed_pad_baseline"] = None
            state["aed_pad_feedback_ready"] = False

        elif step == PULSE_STEP:
            # The pulse check is NOT timed automatically. The trainee
            # needs 5 uninterrupted seconds of correct finger placement.
            state["remaining"] = PULSE_HOLD_SECONDS
            state["deadline"] = None
            state["pulse_hold_started"] = None
            state["pulse_error"] = False
            state["pulse_correct"] = False
            state["pulse_notice"] = "Waiting for finger placement on the pulse sensor."
            state["pulse_sim_anchor"] = time.monotonic()

        elif step < len(STEPS):
            duration = STEPS[step]["duration"]

            state["remaining"] = duration
            state["deadline"] = time.monotonic() + duration

        elif step == RESCUE_BREATH_STEP:
            state["remaining"] = RESCUE_BREATH_DURATION
            state["deadline"] = time.monotonic() + RESCUE_BREATH_DURATION

        else:
            state["remaining"] = 0.0
            state["deadline"] = None

        if step == INTERLOCK_STEP and not state["aed_active"]:
            # Calibrate at rest as soon as the trainee reaches the hand setup.
            # One complete, correct compression here OR on body positioning
            # should jump to the counter with that compression included.
            tracker.reset()
            reader.samples.clear()

        if step == COMPRESSION_STEP:
            if not preserve_compression_tracker:
                tracker.reset()  # New 30-compression set.
            state["compression_fsr_line_index"] = 0
            reader.samples.clear()
            state["sim_anchor"] = time.monotonic()

        reader.play_step_sound()
        draw_screen.refresh()

    def open_aed_pathway():
        """Interrupt any active screen and resume it at precisely its old state."""
        if state["screen"] not in ("training", "paused", "review"):
            return
        if state["aed_active"]:
            return  # Never recursively enter another AED workflow.

        now = time.monotonic()
        saved = {
            "screen": state["screen"],
            "step": state["step"],
            "remaining": (
                max(0.0, state["deadline"] - now)
                if state["deadline"] is not None
                else state["remaining"]
            ),
            "had_deadline": state["deadline"] is not None,
            "pulse_error": state["pulse_error"],
            "pulse_correct": state["pulse_correct"],
            "pulse_notice": state["pulse_notice"],
            "pulse_hold_started": state["pulse_hold_started"],
            "pulse_sim_anchor": state["pulse_sim_anchor"],
            "sim_anchor": state["sim_anchor"],
            "test_scene_index": state["test_scene_index"],
            "test_scene_started": state["test_scene_started"],
            "active_errors": dict(state["active_errors"]),
            "review_index": state["review_index"],
            "interrupted_at": now,
        }
        if state["screen"] == "paused" and state["paused_at"] is not None:
            state["paused_total"] += max(0.0, now - state["paused_at"])
            state["paused_at"] = None

        state["aed_return"] = saved
        state["aed_active"] = True
        state["active_errors"].clear()
        sync_error_audio()
        # Clothing removal is the first part of the separate AED workflow.
        enter_step(AED_REMOVAL_STEP)

    def return_from_aed():
        """Restore the interrupted screen, remaining time and its counters."""
        saved = state["aed_return"]
        if not saved:
            return
        now = time.monotonic()
        interruption = now - saved["interrupted_at"]
        state["aed_active"] = False
        state["aed_return"] = None
        state["active_errors"].clear()
        clear_error("aed")
        state["step"] = saved["step"]
        state["screen"] = saved["screen"]
        state["remaining"] = saved["remaining"]
        state["deadline"] = (
            (now + saved["remaining"] if saved["had_deadline"] else None)
            if saved["screen"] == "training"
            else None
        )
        state["pulse_error"] = saved["pulse_error"]
        state["pulse_correct"] = saved["pulse_correct"]
        state["pulse_notice"] = saved["pulse_notice"]
        state["review_index"] = saved["review_index"]
        state["test_scene_index"] = saved["test_scene_index"]
        for field in (
            "pulse_hold_started",
            "pulse_sim_anchor",
            "sim_anchor",
            "test_scene_started",
        ):
            value = saved[field]
            state[field] = value + interruption if value is not None else None
        if saved["step"] in (INTERLOCK_STEP, BODY_POSITION_STEP, COMPRESSION_STEP):
            tracker.resume_after(interruption)
        state["active_errors"] = saved["active_errors"]
        state["paused_at"] = now if saved["screen"] == "paused" else None
        reader.samples.clear()
        sync_error_audio()
        reader.play_step_sound()
        draw_screen.refresh()

    def set_aed_phase(phase):
        """Advance the instructor-guided AED simulation (never controls an AED)."""
        if state["screen"] != "training" or state["step"] != AED_STEP:
            return
        if phase == "analysis" and not state["aed_pad_valid"]:
            ui.notify("Place both AED pads before continuing.", color="warning")
            return
        if phase not in ("pads", "analysis", "shock"):
            return
        if phase != "pads":
            clear_error("aed")
        if TEST_MODE:
            # Keep the automated storyboard aligned if an instructor uses
            # the optional manual AED buttons during the demo.
            sequence = ("neutral", "wrong", "correct", "analysis", "shock")
            state["test_scene_index"] = (
                sequence.index(phase) if phase in ("analysis", "shock") else 0
            )
            state["test_scene_started"] = time.monotonic()
        changed = state["aed_phase"] != phase
        state["aed_phase"] = phase
        state["aed_phase_since"] = time.monotonic()
        if changed:
            reader.play_step_sound()
        draw_screen.refresh()

    def finish_aed_step():
        # The AED workflow returns to its interrupted step, not to interlock.
        if state["screen"] == "training" and state["step"] == AED_STEP:
            return_from_aed()

    def start_training():
        if not reader.is_live:
            ui.notify(
                "Manikin not connected",
                color="warning",
            )
            return

        if state["torso"] is None:
            ui.notify(
                "Select a torso size before starting.",
                color="warning",
            )
            return

        sync_error_audio()
        state["session_started_at"] = time.monotonic()
        state["paused_total"] = 0.0
        state["session_duration"] = 0.0
        state["mistakes"].clear()
        state["review_mistakes"].clear()
        state["review_mistake_signatures"].clear()
        state["active_errors"].clear()
        state["review_index"] = 0
        state["completed_sets"] = 0
        state["aed_active"] = False
        state["aed_return"] = None
        enter_step(0)

    def pause_training():
        if state["screen"] != "training":
            return

        if state["deadline"] is not None:
            state["remaining"] = max(
                0.0,
                state["deadline"] - time.monotonic(),
            )

        state["deadline"] = None
        state["paused_at"] = time.monotonic()
        state["screen"] = "paused"
        sync_error_audio()

        draw_screen.refresh()

    def resume_training():
        if not reader.is_live:
            ui.notify(
                "Manikin not connected",
                color="warning",
            )
            return

        if state["screen"] != "paused":
            return

        now = time.monotonic()

        pause_duration = now - state["paused_at"] if state["paused_at"] else 0.0
        state["paused_total"] += pause_duration

        if (
            state["step"] < len(STEPS) and state["step"] not in (PULSE_STEP, AED_STEP)
        ) or state["step"] == RESCUE_BREATH_STEP:
            state["deadline"] = now + state["remaining"]

        if TEST_MODE and state["test_scene_started"] is not None:
            state["test_scene_started"] += pause_duration

        if state["step"] == AED_STEP:
            # Freeze the AED test demonstration while paused.
            for field in ("aed_sim_anchor", "aed_phase_since", "aed_pad_valid_since"):
                if state[field] is not None:
                    state[field] += pause_duration

        if state["step"] == PULSE_STEP:
            # Exclude paused time from the 5-second finger-placement hold.
            if state["pulse_hold_started"] is not None:
                state["pulse_hold_started"] += pause_duration
            if state["pulse_sim_anchor"] is not None:
                state["pulse_sim_anchor"] += pause_duration

        if state["step"] in (INTERLOCK_STEP, BODY_POSITION_STEP, COMPRESSION_STEP):
            tracker.resume_after(pause_duration)

            if state["sim_anchor"] is not None:
                state["sim_anchor"] += pause_duration

            reader.samples.clear()

        state["paused_at"] = None
        state["screen"] = "training"
        sync_error_audio()

        draw_screen.refresh()

    def restart_training():
        # Restart the simulated connection sequence, then wait for manual Start.
        if TEST_MODE:
            reader.test_started_at = time.monotonic()
        # Stop any active error sound before wiping session data.
        state["screen"] = "ready"
        sync_error_audio()
        tracker.reset()

        state.update(
            screen="ready",
            step=0,
            deadline=None,
            remaining=STEPS[0]["duration"],
            paused_at=None,
            completed_sets=0,
            compression_fsr_line_index=0,
            pulse_error=False,
            pulse_correct=False,
            pulse_hold_started=None,
            pulse_sim_anchor=None,
            pulse_notice="Waiting for finger placement on the pulse sensor.",
            aed_phase="pads",
            aed_pad_valid=False,
            aed_phase_since=None,
            aed_pad_valid_since=None,
            aed_sim_anchor=None,
            aed_pad_baseline=None,
            aed_pad_feedback_ready=False,
            session_started_at=None,
            paused_total=0.0,
            session_duration=0.0,
            mistakes=[],
            review_mistakes=[],
            review_mistake_signatures=set(),
            active_errors={},
            review_index=0,
            test_scene_index=0,
            test_scene_started=None,
            aed_active=False,
            aed_return=None,
        )

        draw_screen.refresh()

    # --------------------------------------------------
    # KEYBOARD SHORTCUTS
    # --------------------------------------------------

    def on_key(e: events.KeyEventArguments):
        if not e.action.keydown or e.action.repeat:
            return

        if e.key.escape and state["screen"] == "training":
            pause_training()

        elif e.key.enter and state["screen"] == "paused":
            resume_training()

        elif e.key.enter and state["screen"] == "ready":
            start_training()

        elif e.key.enter and state["screen"] == "review":
            next_mistake()

    ui.keyboard(on_key=on_key)

    def refresh_connection():
        reader.reconnect()
        reader.poll()

        if "status" in widgets:
            widgets["status"].set_text(reader.status)
        if "connection_detail" in widgets:
            widgets["connection_detail"].set_text(reader.connection_detail)
        if "start" in widgets:
            widgets["start"].set_enabled(reader.is_live and state["torso"] is not None)

        if reader.connection_detail:
            ui.notify(
                reader.connection_detail,
                type="warning" if reader.connection_error else "info",
            )

    # --------------------------------------------------
    # DISPLAY SCREENS
    # --------------------------------------------------

    @ui.refreshable
    def draw_screen():
        widgets.clear()

        with ui.column().classes(
            "w-full min-h-screen items-center justify-center px-5 py-10 " "screen-shell"
        ):
            with ui.column().classes("w-full max-w-3xl screen-content"):

                # Header
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(
                        "TEST MODE" if TEST_MODE else "ESP32 LIVE SENSOR TEST"
                    ).classes("text-xs text-gray-500")

                with ui.card().classes(
                    "prototype-card w-full items-stretch screen-card "
                    f"screen-{state['screen']} "
                    f"training-step-{state['step']}"
                    if state["screen"] == "training"
                    else f"prototype-card w-full items-stretch screen-card screen-{state['screen']}"
                ):

                    # ------------------------------
                    # TRAINING SUMMARY
                    # ------------------------------

                    if state["screen"] == "summary":
                        with ui.column().classes(
                            "w-full items-center text-center summary-content"
                        ):
                            ui.label("Training Summary").classes("summary-heading")
                            ui.label(
                                "Training is complete; review recorded mistakes or "
                                "restart."
                                if state["review_mistakes"]
                                else "Training is complete with no mistakes recorded."
                            ).classes("subhead")
                            ui.label(
                                f"Total Time: {format_duration(state['session_duration'])}"
                            ).classes("summary-metric")
                            ui.label(
                                f"Mistakes Made: {len(state['review_mistakes'])}"
                            ).classes("summary-metric")

                            with ui.column().classes(
                                "w-full items-stretch summary-actions"
                            ):
                                ui.button(
                                    "Restart",
                                    on_click=restart_training,
                                    icon="restart_alt",
                                ).classes("primary-action w-full").props("no-caps")

                                review_button = (
                                    ui.button(
                                        "Mistake Review",
                                        on_click=open_mistake_review,
                                        icon="fact_check",
                                    )
                                    .classes("primary-action w-full")
                                    .props("no-caps")
                                )
                                review_button.set_enabled(
                                    bool(state["review_mistakes"])
                                )

                    # ------------------------------
                    # MISTAKE REVIEW (MANUAL ADVANCE)
                    # ------------------------------

                    elif state["screen"] == "review":
                        events = state["review_mistakes"]
                        if events:
                            i = state["review_index"]
                            mistake = events[i]
                            ui.label(f"Mistake {i + 1} of {len(events)}").classes(
                                "review-counter w-full"
                            )

                            # Recreate the same red-X error-screen layout.
                            with ui.column().classes("w-full feedback-header"):
                                with ui.row().classes(
                                    "w-full items-center justify-center "
                                    "pulse-error-row multi-error-row flex-nowrap"
                                ):
                                    if (MEDIA_DIR / ERROR_X_IMAGE).is_file():
                                        ui.image(
                                            "/training_media/" + ERROR_X_IMAGE
                                        ).classes("pulse-error-icon")
                                    else:
                                        ui.icon("cancel", color="negative", size="78px")

                                    ui.label(mistake["heading"]).classes(
                                        "pulse-error-heading"
                                    )

                                    if (MEDIA_DIR / ERROR_X_IMAGE).is_file():
                                        ui.image(
                                            "/training_media/" + ERROR_X_IMAGE
                                        ).classes("pulse-error-icon")
                                    else:
                                        ui.icon("cancel", color="negative", size="78px")

                                ui.label(mistake["correction"]).classes(
                                    "subhead w-full text-center"
                                )

                            video_name = mistake["video"]
                            image_name = mistake["image"]
                            if video_name and (MEDIA_DIR / video_name).is_file():
                                ui.video(
                                    "/training_media/" + video_name,
                                    controls=False,
                                    autoplay=True,
                                    muted=True,
                                    loop=True,
                                ).classes("rounded-xl review-media").props(
                                    "playsinline"
                                )
                            elif image_name and (MEDIA_DIR / image_name).is_file():
                                ui.image("/training_media/" + image_name).classes(
                                    "rounded-xl review-media"
                                )
                            else:
                                with ui.column().classes(
                                    "video-placeholder w-full items-center "
                                    "justify-center gap-3"
                                ):
                                    ui.icon("image_not_supported", size="66px")

                            with ui.column().classes(
                                "w-full self-center items-stretch review-actions"
                            ):
                                is_last = i == len(events) - 1
                                if i > 0:
                                    ui.button(
                                        "Previous Mistake",
                                        on_click=previous_mistake,
                                        icon="arrow_back",
                                    ).classes("secondary-action w-full").props(
                                        "no-caps color=black text-color=white"
                                    ).style(
                                        "border: 1px solid white"
                                    )
                                if is_last:
                                    ui.button(
                                        "Back to Summary",
                                        on_click=back_to_summary,
                                        icon="arrow_forward",
                                    ).classes("secondary-action w-full").props(
                                        "outline no-caps color=black"
                                    )
                                else:
                                    ui.button(
                                        "Next Mistake",
                                        on_click=next_mistake,
                                        icon="arrow_forward",
                                    ).classes("primary-action w-full").props("no-caps")
                                    ui.button(
                                        "Back to Summary",
                                        on_click=back_to_summary,
                                    ).classes("secondary-action w-full").props(
                                        "outline no-caps"
                                    )
                        else:
                            ui.label("No Mistakes to Review").classes("heading")
                            ui.label("Return to the summary to continue.").classes(
                                "subhead"
                            )
                            ui.button("Back to Summary", on_click=back_to_summary)

                    # ------------------------------
                    # READY SCREEN
                    # ------------------------------

                    elif state["screen"] == "ready":

                        with ui.column().classes(
                            "w-full items-center " "text-center gap-3"
                        ):
                            ui.label("Ready to Start").classes("heading ready-heading")

                        with ui.row().classes(
                            "w-full items-center justify-center " "gap-3 flex-wrap"
                        ):
                            widgets["status"] = ui.label(reader.status).classes(
                                "connection-status "
                                + (
                                    "status-connected"
                                    if reader.is_live
                                    else "status-disconnected"
                                )
                            )
                            ui.button(
                                icon="refresh",
                                on_click=refresh_connection,
                            ).props("round flat").tooltip("Refresh connection")

                        widgets["connection_detail"] = ui.label(
                            reader.connection_detail
                        ).classes("w-full text-center text-sm text-gray-500")

                        with ui.column().classes("w-full items-center gap-2"):
                            ui.select(
                                options={
                                    "Small": "Small torso (without foam)",
                                    "Big": "Large torso (with foam)",
                                },
                                value=state["torso"],
                                label="Torso size",
                                on_change=choose_torso,
                            ).props(
                                "outlined " 'popup-content-class="torso-select-options"'
                            ).classes(
                                "w-full text-left torso-select self-center"
                            )

                        widgets["start"] = (
                            ui.button(
                                "Start training",
                                on_click=start_training,
                                icon="play_arrow",
                            )
                            .classes("primary-action w-full")
                            .props("no-caps size=lg")
                        )

                        widgets["start"].set_enabled(
                            reader.is_live and state["torso"] is not None
                        )

                        ui.label(
                            "TEST MODE: Select a torso and click Start training (or press Enter). "
                            "The demonstration advances automatically once started; "
                            "press Esc to pause."
                            if TEST_MODE and not TEST_AUTO_START
                            else (
                                "TEST MODE: training starts automatically after the connected "
                                "screen. Press Enter to start sooner."
                                if TEST_MODE
                                else "Press Enter to start. During training, press Esc to pause."
                            )
                        ).classes(
                            "w-full text-center text-sm text-gray-500 font-semibold"
                        )

                    # ------------------------------
                    # TRAINING SCREENS
                    # ------------------------------

                    elif state["screen"] == "training":
                        step = state["step"]

                        # Timed instruction steps
                        if step < len(STEPS):
                            item = STEPS[step]

                            if step == AED_STEP:
                                # A single AED stage with pad validation, analysis,
                                # and a conditional shock. No simulated button
                                # controls an actual AED or determines heart rhythm.
                                phase = state["aed_phase"]
                                if phase == "pads":
                                    with ui.row().classes("aed-layout"):
                                        with ui.column().classes(
                                            "aed-instructions items-center text-center"
                                        ):
                                            make_error_aware_header(
                                                "aed",
                                                "Place AED Pads",
                                                "Place one pad on the upper right "
                                                "chest and one on the lower left; "
                                                "if they may touch, use front-and-back "
                                                "placement.",
                                            )

                                            if (
                                                MEDIA_DIR / "aed_pad_placement.mp4"
                                            ).is_file():
                                                ui.video(
                                                    "/training_media/"
                                                    "aed_pad_placement.mp4",
                                                    controls=False,
                                                    autoplay=True,
                                                    muted=True,
                                                    loop=True,
                                                ).classes(
                                                    "w-full rounded-xl aed-video"
                                                ).props(
                                                    "playsinline"
                                                )
                                            elif (
                                                MEDIA_DIR / "aed_pad_placement.png"
                                            ).is_file():
                                                ui.image(
                                                    "/training_media/aed_pad_placement.png"
                                                ).classes("rounded-xl aed-image")
                                            elif (
                                                MEDIA_DIR / "aed_pad_placement.webp"
                                            ).is_file():
                                                ui.image(
                                                    "/training_media/aed_pad_placement.webp"
                                                ).classes("rounded-xl aed-image")
                                            else:
                                                with ui.column().classes(
                                                    "video-placeholder w-full "
                                                    "items-center justify-center "
                                                    "aed-demo-placeholder"
                                                ):
                                                    ui.icon(
                                                        "monitor_heart", size="82px"
                                                    )

                                        with ui.column().classes(
                                            "aed-controls items-stretch"
                                        ):
                                            widgets["aed_pad_status"] = ui.label(
                                                "Waiting for both AED pad sensors."
                                            ).classes("aed-pad-status font-bold")

                                            # Keep pad-contact checks internally, but do not
                                            # show raw FSR sensor values on the AED screen.

                                            widgets["aed_continue"] = (
                                                ui.button(
                                                    "Pads placed — Continue",
                                                    on_click=lambda: set_aed_phase(
                                                        "analysis"
                                                    ),
                                                    icon="check_circle",
                                                )
                                                .classes("primary-action w-full")
                                                .props("no-caps")
                                            )
                                            widgets["aed_continue"].set_enabled(
                                                state["aed_pad_valid"]
                                            )

                                            ui.button(
                                                "No AED available — Continue CPR",
                                                on_click=finish_aed_step,
                                                icon="arrow_forward",
                                            ).classes("secondary-action w-full").props(
                                                "outline no-caps"
                                            )

                                elif phase == "analysis":
                                    with ui.row().classes("aed-layout"):
                                        with ui.column().classes(
                                            "aed-instructions items-center text-center"
                                        ):
                                            with ui.column().classes(
                                                "w-full feedback-header"
                                            ):
                                                make_neutral_heading("AED Analysis")
                                                ui.label(
                                                    "Clear the person and follow the AED "
                                                    "prompts; this manikin cannot analyze "
                                                    "heart rhythm."
                                                ).classes("subhead")
                                            ui.icon(
                                                "monitor_heart", size="82px"
                                            ).classes("text-gray-600")

                                        with ui.column().classes(
                                            "aed-controls items-stretch"
                                        ):
                                            ui.button(
                                                "AED Advises a Shock",
                                                on_click=lambda: set_aed_phase("shock"),
                                                icon="bolt",
                                            ).classes("primary-action w-full").props(
                                                "no-caps"
                                            )
                                            ui.button(
                                                "No Shock Advised — Begin CPR",
                                                on_click=finish_aed_step,
                                                icon="arrow_forward",
                                            ).classes("secondary-action w-full").props(
                                                "outline no-caps"
                                            )

                                else:  # phase == "shock"
                                    with ui.row().classes("aed-layout"):
                                        with ui.column().classes(
                                            "aed-instructions items-center text-center"
                                        ):
                                            with ui.column().classes(
                                                "w-full feedback-header"
                                            ):
                                                make_neutral_heading("Clear for Shock")
                                                ui.label(
                                                    "Shock only if advised by the AED; "
                                                    "keep everyone clear, as this site "
                                                    "cannot deliver a shock."
                                                ).classes("subhead")
                                            ui.icon("bolt", size="82px").classes(
                                                "text-gray-600"
                                            )

                                        with ui.column().classes(
                                            "aed-controls items-stretch"
                                        ):
                                            ui.button(
                                                "Shock Delivered — Begin CPR",
                                                on_click=finish_aed_step,
                                                icon="arrow_forward",
                                            ).classes("primary-action w-full").props(
                                                "no-caps"
                                            )

                            elif step == PULSE_STEP and state["pulse_error"]:
                                # Error presentation matches the supplied reference:
                                # large red X icons around the word "Wrong".
                                with ui.column().classes("w-full feedback-header"):
                                    with ui.row().classes(
                                        "w-full items-center justify-center "
                                        "pulse-error-row flex-nowrap"
                                    ):
                                        for position in range(3):
                                            if position == 1:
                                                ui.label(
                                                    "Wrong Finger Placement"
                                                ).classes("pulse-error-heading")
                                            elif (
                                                MEDIA_DIR / PULSE_ERROR_IMAGE
                                            ).is_file():
                                                ui.image(
                                                    "/training_media/"
                                                    + PULSE_ERROR_IMAGE
                                                ).classes("pulse-error-icon")
                                            else:
                                                ui.icon(
                                                    "cancel",
                                                    color="negative",
                                                    size="78px",
                                                )

                                    ui.label(
                                        "Place two fingers beside the windpipe on the "
                                        "side of the neck."
                                    ).classes("subhead w-full text-center")

                            else:
                                with ui.column().classes(
                                    "w-full items-center text-center feedback-header"
                                ):
                                    make_neutral_heading(
                                        item["heading"],
                                        status=(
                                            "correct"
                                            if step == PULSE_STEP
                                            and state["pulse_correct"]
                                            else "neutral"
                                        ),
                                    )
                                    ui.label(item["instruction"]).classes("subhead")

                                    if step == PULSE_STEP:
                                        widgets["pulse_progress"] = ui.label(
                                            state["pulse_notice"]
                                        ).classes(
                                            "pulse-countdown font-bold text-gray-600 "
                                            "text-center"
                                        )

                            # AED's pads screen renders its own video and controls.
                            # Other instructional steps retain their media layout.
                            image_name = item.get("image") if step != AED_STEP else None
                            video_name = item.get("video") if step != AED_STEP else None

                            if image_name and (MEDIA_DIR / image_name).is_file():
                                ui.image("/training_media/" + image_name).classes(
                                    "w-full self-center rounded-xl training-image"
                                )

                            elif video_name and (MEDIA_DIR / video_name).is_file():
                                ui.video(
                                    "/training_media/" + video_name,
                                    controls=False,
                                    autoplay=True,
                                    muted=True,
                                    loop=True,
                                ).classes("w-full rounded-xl training-video").props(
                                    "playsinline"
                                )

                            elif step != AED_STEP:
                                with ui.column().classes(
                                    "video-placeholder w-full "
                                    "items-center justify-center "
                                    "gap-4 p-6"
                                ):
                                    ui.icon(
                                        item["icon"],
                                        size="82px",
                                    ).classes("text-gray-500")

                        # ------------------------------
                        # CHEST COMPRESSIONS
                        # ------------------------------

                        elif step == COMPRESSION_STEP:

                            make_error_aware_header(
                                "compression",
                                "Perform 30 Chest Compressions",
                                "Press hard and fast. Keep your arms straight "
                                "and allow full recoil.",
                                initial_status="neutral",
                            )

                            video_name = "chest_compressions.mp4"
                            compression_video = MEDIA_DIR / video_name

                            if compression_video.is_file():
                                ui.video(
                                    "/training_media/" + video_name,
                                    controls=False,
                                    autoplay=True,
                                    muted=True,
                                    loop=True,
                                ).classes(
                                    "self-center rounded-xl training-video"
                                ).props(
                                    "playsinline"
                                )
                            else:
                                with ui.column().classes(
                                    "video-placeholder w-full items-center "
                                    "justify-center gap-4 p-6"
                                ):
                                    ui.icon(
                                        "play_circle_outline",
                                        size="82px",
                                    ).classes("text-gray-500")

                            if TEST_MODE:
                                ui.label(
                                    "TEST MODE: displaying each compression "
                                    "feedback screen for 10 seconds."
                                ).classes("text-sm text-gray-500 font-bold")

                        # ------------------------------
                        # TIMED RESCUE BREATHS
                        # ------------------------------

                        elif step == RESCUE_BREATH_STEP:
                            with ui.column().classes(
                                "w-full items-center text-center feedback-header"
                            ):
                                make_neutral_heading("Give Two Breaths")
                                ui.label(
                                    "Open the airway, give two gentle breaths, and "
                                    "watch for chest rise."
                                ).classes("subhead")

                            video_name = "rescue_breaths.mp4"
                            rescue_video = MEDIA_DIR / video_name

                            if rescue_video.is_file():
                                ui.video(
                                    "/training_media/" + video_name,
                                    controls=False,
                                    autoplay=True,
                                    muted=True,
                                    loop=True,
                                ).classes("w-full rounded-xl training-video").props(
                                    "playsinline"
                                )
                            else:
                                with ui.column().classes(
                                    "video-placeholder w-full items-center "
                                    "justify-center gap-4 p-6"
                                ):
                                    ui.icon("air", size="82px").classes("text-gray-500")

                            ui.label(
                                f"Completed compression sets: "
                                f"{state['completed_sets']}"
                            ).classes("text-sm text-gray-500 font-bold")

                        # ------------------------------
                        # FUTURE STEP PLACEHOLDER
                        # ------------------------------

                        else:
                            make_neutral_heading("Step Not Available")
                            ui.label(
                                "This training step has not been added yet."
                            ).classes("subhead")

                        # ------------------------------
                        # SENSOR DIAGNOSTICS
                        # ------------------------------

                        with ui.row().classes("w-full training-footer"):
                            if step not in (
                                INTERLOCK_STEP,
                                BODY_POSITION_STEP,  # Purely instructional; no sensor reads.
                                RESCUE_BREATH_STEP,
                                AED_STEP,
                            ):
                                with ui.expansion(
                                    "Sensor diagnostics (live)",
                                    icon="sensors",
                                ).classes("w-full sensor-diagnostics"):

                                    with ui.row().classes(
                                        "w-full justify-center " "gap-4 flex-wrap"
                                    ):
                                        diagnostics = [
                                            ("Potentiometer", "Potentiometer"),
                                            ("FSR1", "FSR 1 (top)"),
                                            ("FSR2", "FSR 2 (bottom)"),
                                        ]
                                        if step == PULSE_STEP:
                                            diagnostics.append(
                                                (PULSE_SENSOR_KEY, "Pulse FSR")
                                            )

                                        for key, title in diagnostics:
                                            with ui.column().classes(
                                                "items-center bg-gray-100 "
                                                "rounded-lg p-3 min-w-32"
                                            ):
                                                ui.label(title).classes("font-bold")

                                                widgets[key] = ui.label("--").classes(
                                                    "sensor-value"
                                                )

                                    if step == COMPRESSION_STEP:
                                        widgets["count"] = ui.label(
                                            "Recorded: 0 / 30"
                                        ).classes("text-base font-bold")

                                        widgets["bpm"] = ui.label(
                                            "Estimated rate: -- BPM"
                                        ).classes("text-base font-bold")

                            with ui.column().classes(
                                "training-pause-control items-center gap-1"
                            ):
                                ui.button(
                                    on_click=pause_training,
                                    icon="pause",
                                ).classes("training-pause-button").props(
                                    'square aria-label="Pause"'
                                ).tooltip(
                                    "Pause"
                                )
                                ui.label("Press Esc to pause").classes("pause-shortcut")

                            # AED is a detour, not a nested detour: hide its
                            # button completely while any AED stage is active.
                            if not state["aed_active"]:
                                ui.button(
                                    "AED",
                                    on_click=open_aed_pathway,
                                    icon="monitor_heart",
                                ).classes("aed-quick-button aed-footer-control").props(
                                    "no-caps"
                                )

                    # ------------------------------
                    # PAUSED SCREEN
                    # ------------------------------

                    elif state["screen"] == "paused":
                        with ui.column().classes(
                            "w-full items-center " "text-center gap-3"
                        ):
                            ui.label("Paused").classes("heading")

                            ui.label(
                                "Training is paused; resume when you are ready."
                            ).classes("subhead")

                        ui.button(
                            "Resume training",
                            on_click=resume_training,
                            icon="play_arrow",
                        ).classes("primary-action w-full").props("no-caps")

                        ui.button(
                            "End training and See summary",
                            on_click=finish_training,
                            icon="summarize",
                        ).classes("secondary-action w-full").props("outline no-caps")

                        ui.button(
                            "Restart training",
                            on_click=restart_training,
                            icon="restart_alt",
                        ).classes("secondary-action w-full").props("outline no-caps")

                    # Paused / Review: keep AED bottom-right only when not
                    # already in the separate AED pathway.
                    if (
                        state["screen"] in ("paused", "review")
                        and not state["aed_active"]
                    ):
                        ui.button(
                            "AED", on_click=open_aed_pathway, icon="monitor_heart"
                        ).classes("aed-quick-button aed-corner-button").props("no-caps")

    draw_screen()

    # --------------------------------------------------
    # DETERMINISTIC, FULL WALKTHROUGH FOR TEST_MODE
    # --------------------------------------------------

    def test_scenes(step):
        """List the exact 10-second demonstrations for sensor-based steps."""
        if step == PULSE_STEP:
            return ("neutral", "wrong", "correct")
        if step == AED_STEP:
            return ("neutral", "wrong", "correct", "analysis", "shock")
        if step == COMPRESSION_STEP:
            return ("neutral", "hands", "depth", "slow", "fast", "correct")
        return ()

    def test_advance_scene(now, scenes):
        """Move to the next scene or step, never invoking live sensor logic."""
        current_index = state["test_scene_index"]
        if current_index + 1 < len(scenes):
            state["test_scene_index"] += 1
            state["test_scene_started"] = now
            if state["step"] == AED_STEP:
                next_scene = scenes[state["test_scene_index"]]
                if next_scene in ("analysis", "shock"):
                    clear_error("aed")
                    state["aed_phase"] = next_scene
                    state["aed_phase_since"] = now
                    reader.play_step_sound()
                    draw_screen.refresh()
            return

        if state["step"] == COMPRESSION_STEP:
            tracker.count = TARGET_COMPRESSIONS
            state["completed_sets"] += 1
            enter_step(RESCUE_BREATH_STEP)
        elif state["step"] == AED_STEP:
            finish_aed_step()
        else:
            enter_step(state["step"] + 1)

    def update_test_walkthrough(now):
        """Drive the whole interface from fixed timing, without any ESP32.

        Shows a disconnected Ready screen for 3 s, then a connected Ready
        screen where the trainee selects their torso and clicks Start (or
        presses Enter). After starting, training and error demonstrations
        auto-advance; pause/resume and Mistake Review remain manual.
        """
        reader.poll()  # Provides simulated connection / diagnostics only.

        if state["screen"] == "ready":
            connected = reader.is_live
            widgets["status"].set_text(reader.status)
            widgets["connection_detail"].set_text(reader.connection_detail)
            widgets["status"].classes(
                add="status-connected" if connected else "status-disconnected",
                remove="status-disconnected" if connected else "status-connected",
            )
            widgets["start"].set_enabled(connected and state["torso"] is not None)
            if (
                TEST_AUTO_START
                and connected
                and now - reader.test_started_at
                >= TEST_DISCONNECTED_SECONDS + TEST_CONNECTED_SCREEN_SECONDS
            ):
                if state["torso"] is None:
                    state["torso"] = TEST_TORSO
                start_training()
            return

        if state["screen"] != "training":
            return  # Paused/summary/review screens remain instructor-controlled.

        step = state["step"]
        scenes = test_scenes(step)

        if not scenes:
            # Non-sensor instruction and breathing screens use the normal timer.
            if state["deadline"] is not None and now >= state["deadline"]:
                if step == RESCUE_BREATH_STEP:
                    if state["completed_sets"] < 2:
                        enter_step(COMPRESSION_STEP)
                    else:
                        enter_step(RESCUE_BREATH_STEP + 1)
                else:
                    enter_step(step + 1)
            return

        scene = scenes[state["test_scene_index"]]
        started = state["test_scene_started"]
        elapsed = max(0.0, now - started) if started is not None else 0.0
        scene_duration = (
            TEST_SENSOR_SCREEN_SECONDS + 5.0
            if step == AED_STEP and scene in ("analysis", "shock")
            else (
                PULSE_CHECK_SECONDS
                if step == PULSE_STEP
                else TEST_SENSOR_SCREEN_SECONDS
            )
        )
        remaining = max(0.0, scene_duration - elapsed)

        if step == PULSE_STEP:
            is_wrong = scene == "wrong"
            is_correct = scene == "correct"
            reader.values[PULSE_SENSOR_KEY] = (
                TEST_PULSE_WRONG_READING
                if is_wrong
                else TEST_PULSE_CORRECT_READING if is_correct else 0
            )
            reader.last_pulse_reading = now
            state["pulse_notice"] = (
                f"Correct finger placement. Hold for {remaining:.0f} more seconds."
                if is_correct
                else (
                    "Move your fingers beside the windpipe."
                    if is_wrong
                    else "Waiting for finger placement."
                )
            )
            if is_wrong:
                record_error(
                    "pulse",
                    "Wrong Finger Placement",
                    "Incorrect Finger Placement",
                    "Place your index and middle fingers on the side of the neck, "
                    "just beside the windpipe.",
                )
            else:
                clear_error("pulse")
            if state["pulse_error"] != is_wrong or state["pulse_correct"] != is_correct:
                state["pulse_error"] = is_wrong
                state["pulse_correct"] = is_correct
                draw_screen.refresh()
            elif "pulse_progress" in widgets:
                widgets["pulse_progress"].set_text(state["pulse_notice"])

        elif step == AED_STEP:
            if scene in ("neutral", "wrong", "correct"):
                if scene == "correct":
                    top, bottom = 1650, 1650
                    state["aed_pad_valid"] = True
                    update_error_aware_header(
                        "aed",
                        "Place AED Pads",
                        "Both AED pads are correctly placed.",
                        status="correct",
                    )
                    widgets["aed_pad_status"].set_text("Both pad sensors detected.")
                elif scene == "wrong":
                    top, bottom = 1650, 300
                    state["aed_pad_valid"] = False
                    update_error_aware_header(
                        "aed",
                        "Wrong Pad Placement",
                        "Pad placement is wrong.",
                        "Check that both AED pads are correctly positioned and making "
                        "firm contact with the chest.",
                    )
                    widgets["aed_pad_status"].set_text("Wrong pad placement.")
                else:
                    top, bottom = 200, 200
                    state["aed_pad_valid"] = False
                    update_error_aware_header(
                        "aed",
                        "Place AED Pads",
                        "Waiting for AED pad-sensor readings.",
                        status="neutral",
                    )
                    widgets["aed_pad_status"].set_text("Waiting for both AED pads.")
                reader.values["FSR1"] = top
                reader.values["FSR2"] = bottom
                widgets["aed_continue"].set_enabled(state["aed_pad_valid"])

        elif step == COMPRESSION_STEP:
            # One full 10-second initial screen, four independent error
            # screens, then 10 seconds of correct compressions. The same
            # sequence runs for both sets before the rescue-breath screen.
            if scene == "neutral":
                tracker.count = 0
                tracker.bpm = None
                tracker.message = "Begin Compressions"
                reader.values.update({"Potentiometer": 2700, "FSR1": 0, "FSR2": 500})
                update_error_aware_header(
                    "compression",
                    "Perform 30 Chest Compressions",
                    "Press hard and fast with your arms straight, allowing full recoil.",
                    status="neutral",
                )
            else:
                # Visual count is illustrative; the test does not measure
                # physical compressions and does not require the ESP32.
                tracker.count = min(
                    29,
                    max(
                        1,
                        (state["test_scene_index"] - 1) * 6
                        + int(6 * elapsed / TEST_SENSOR_SCREEN_SECONDS),
                    ),
                )
                rate = 80 if scene == "slow" else 140 if scene == "fast" else 110
                tracker.bpm = float(rate)
                top, bottom, pot = 2500, 800, 1550
                if state["torso"] == "Big":
                    top, bottom = 3000, 700
                if scene == "hands":
                    top, bottom = 3100, 1200 if state["torso"] == "Small" else 1800
                    if state["torso"] == "Big":
                        top, bottom = 3500, 900
                elif scene == "depth":
                    pot = 2100
                reader.values.update(
                    {"Potentiometer": pot, "FSR1": top, "FSR2": bottom}
                )

                feedback = {
                    "hands": (
                        "Adjust Hand Placement",
                        "Incorrect Hand Placement",
                        "Keep both hands centered over the lower half of the "
                        "breastbone, moving them up if they are too low.",
                    ),
                    "depth": (
                        "Press Deeper",
                        "Compression Too Shallow",
                        "Push down at least 2 inches (5 cm), then let the chest rise completely.",
                    ),
                    "slow": (
                        "Speed Up",
                        "Compression Rate Too Slow",
                        "Aim for 100–120 compressions per minute, keeping an even rhythm.",
                    ),
                    "fast": (
                        "Slow Down",
                        "Compression Rate Too Fast",
                        "Aim for 100–120 compressions per minute with a steady, controlled rhythm.",
                    ),
                }
                if scene == "correct":
                    update_error_aware_header(
                        "compression",
                        "Perform 30 Chest Compressions",
                        "Press hard and fast with your arms straight, allowing full recoil.",
                        status="correct",
                    )
                else:
                    tracker.message = feedback[scene][0]
                    heading, subtitle, correction = feedback[scene]
                    update_error_aware_header(
                        "compression",
                        heading,
                        subtitle,
                        correction,
                    )
            reader.last_reading = now
            for key in ("Potentiometer", "FSR1", "FSR2"):
                if key in widgets:
                    widgets[key].set_text(str(reader.values[key]))
            widgets["count"].set_text(
                f"Recorded: {tracker.count} / {TARGET_COMPRESSIONS}"
            )
            widgets["bpm"].set_text(
                f"Estimated rate: {tracker.bpm if tracker.bpm is not None else '--'} BPM"
            )

        if elapsed >= scene_duration:
            test_advance_scene(now, scenes)

    # --------------------------------------------------
    # LIVE SENSOR UPDATES AND STEP TIMERS
    # --------------------------------------------------

    def update_ui():
        now = time.monotonic()

        if TEST_MODE:
            update_test_walkthrough(now)
            return

        compression_active = (
            state["screen"] == "training" and state["step"] == COMPRESSION_STEP
        )
        early_compression_active = (
            state["screen"] == "training"
            and not state["aed_active"]
            and state["step"] in (INTERLOCK_STEP, BODY_POSITION_STEP)
        )

        # Simulated compression waveform in TEST_MODE.
        if TEST_MODE and compression_active:
            sample = simulated_compression(
                now - state["sim_anchor"],
                state["torso"],
                "normal" if state["completed_sets"] else None,
            )

            reader.values.update(sample)
            reader.last_reading = now

            tracker.sample(
                sample["Potentiometer"],
                sample["FSR1"],
                sample["FSR2"],
                now,
                state["torso"],
            )

        else:
            reader.poll()

            if early_compression_active and reader.is_live:
                # No error screen on the hand/interlock instruction steps.
                # Simply watch for ONE completed, valid, depth-correct cycle.
                while reader.samples:
                    timestamp, values = reader.samples.popleft()
                    tracker.sample(
                        values["Potentiometer"],
                        values["FSR1"],
                        values["FSR2"],
                        timestamp,
                        state["torso"],
                    )
                    if tracker.count >= 1 and tracker.last_compression_correct:
                        enter_step(COMPRESSION_STEP, preserve_compression_tracker=True)
                        return

            if compression_active and reader.is_live:
                # Keep every potentiometer reading (~50 Hz) for compression
                # depth, count and rate. On alternating serial lines, replace
                # BOTH FSR fields with 500. Treat 500 as a real reading for
                # hand-placement checking as well as diagnostic display.
                while reader.samples:
                    timestamp, values = reader.samples.popleft()
                    placeholder = bool(state["compression_fsr_line_index"] % 2)
                    state["compression_fsr_line_index"] += 1
                    fsr1 = (
                        COMPRESSION_FSR_PLACEHOLDER
                        if placeholder else values["FSR1"]
                    )
                    fsr2 = (
                        COMPRESSION_FSR_PLACEHOLDER
                        if placeholder else values["FSR2"]
                    )

                    # Reflect the processed values in the compression-screen
                    # diagnostics without modifying the Arduino serial feed.
                    reader.values["FSR1"] = fsr1
                    reader.values["FSR2"] = fsr2

                    tracker.sample(
                        values["Potentiometer"],
                        fsr1,
                        fsr2,
                        timestamp,
                        state["torso"],
                    )

            else:
                reader.samples.clear()

        # --------------------------------------------------
        # AED PAD PLACEMENT: BOTH FSR1 AND FSR2 MUST BE > 1000
        # --------------------------------------------------
        aed_active = (
            state["screen"] == "training"
            and state["step"] == AED_STEP
            and state["aed_phase"] == "pads"
        )
        if aed_active:
            if TEST_MODE:
                elapsed = now - state["aed_sim_anchor"]
                if elapsed < TEST_AED_FIRST_PAD_SECONDS:
                    fsr1, fsr2 = 200, 200
                elif elapsed < TEST_AED_BOTH_PADS_SECONDS:
                    fsr1, fsr2 = 1650, 300
                else:
                    fsr1, fsr2 = 1650, 1650
                reader.values["FSR1"] = fsr1
                reader.values["FSR2"] = fsr2
                reader.last_reading = now

            top = reader.values["FSR1"]
            bottom = reader.values["FSR2"]
            contact = reader.is_live and aed_pads_detected(top, bottom)
            feedback_grace_seconds = (
                TEST_SENSOR_SCREEN_SECONDS
                if TEST_MODE
                else AED_PAD_FEEDBACK_GRACE_SECONDS
            )
            feedback_delay_elapsed = (
                now - state["aed_sim_anchor"] >= feedback_grace_seconds
            )

            if reader.is_live and top is not None and bottom is not None:
                if state["aed_pad_baseline"] is None:
                    state["aed_pad_baseline"] = (top, bottom)
                elif not state["aed_pad_feedback_ready"]:
                    base_top, base_bottom = state["aed_pad_baseline"]
                    if (
                        abs(top - base_top) > AED_PAD_SIGNIFICANT_CHANGE
                        or abs(bottom - base_bottom) > AED_PAD_SIGNIFICANT_CHANGE
                    ):
                        state["aed_pad_feedback_ready"] = True

            # Confirmed contact can show success during the startup interval;
            # invalid placement remains neutral until the grace period ends.
            if contact and state["aed_pad_feedback_ready"]:
                if not state["aed_pad_valid"]:
                    state["aed_pad_valid_since"] = now
                state["aed_pad_valid"] = True

            if state["aed_pad_valid"]:
                update_error_aware_header(
                    "aed",
                    "Place AED Pads",
                    "Pad contact detected on both sensors.",
                    status="correct",
                )
                widgets["aed_pad_status"].set_text("Both pad sensors detected.")
                widgets["aed_continue"].set_enabled(True)
            elif not feedback_delay_elapsed:
                update_error_aware_header(
                    "aed",
                    "Place AED Pads",
                    "Waiting for pad-sensor readings.",
                    status="neutral",
                )
                widgets["aed_pad_status"].set_text("Waiting for pad-sensor readings.")
            else:
                update_error_aware_header(
                    "aed",
                    "Wrong Pad Placement",
                    "Pad placement is wrong.",
                    "Check that both AED pads are correctly positioned and making "
                    "firm contact with the chest.",
                )
                widgets["aed_pad_status"].set_text("Wrong pad placement.")

        if TEST_MODE and state["screen"] == "training" and state["step"] == AED_STEP:
            if (
                state["aed_phase"] == "pads"
                and state["aed_pad_valid"]
                and state["aed_pad_valid_since"] is not None
                and now - state["aed_pad_valid_since"] >= TEST_SENSOR_SCREEN_SECONDS
            ):
                set_aed_phase("analysis")
                return
            if (
                state["aed_phase"] in ("analysis", "shock")
                and state["aed_phase_since"] is not None
                and now - state["aed_phase_since"] >= TEST_SENSOR_SCREEN_SECONDS
            ):
                if state["aed_phase"] == "analysis":
                    set_aed_phase("shock")
                else:
                    finish_aed_step()
                return

        # --------------------------------------------------
        # PULSE FINGER PLACEMENT (NO AUTO-ADVANCE ON A TIMER)
        # --------------------------------------------------
        pulse_active = state["screen"] == "training" and state["step"] == PULSE_STEP

        if pulse_active:
            if TEST_MODE:
                # Initially wrong, then correct: demonstrates both screens.
                elapsed_test = now - state["pulse_sim_anchor"]
                reader.values[PULSE_SENSOR_KEY] = (
                    TEST_PULSE_WRONG_READING
                    if elapsed_test < TEST_PULSE_WRONG_SECONDS
                    else TEST_PULSE_CORRECT_READING
                )
                reader.last_pulse_reading = now

            # None deliberately blocks real progression until the FSR
            # has been wired and the threshold has been calibrated.
            threshold = TEST_PULSE_THRESHOLD if TEST_MODE else PULSE_FSR_THRESHOLD
            sensor_ready = (
                reader.is_live and reader.pulse_sensor_live and threshold is not None
            )

            if not TEST_MODE and threshold is None:
                pulse_state = "unconfigured"
            elif not sensor_ready:
                pulse_state = "unavailable"
            elif reader.values[PULSE_SENSOR_KEY] >= threshold:
                pulse_state = "correct"
            else:
                pulse_state = "wrong"

            pulse_grace_seconds = (
                TEST_SENSOR_SCREEN_SECONDS
                if TEST_MODE
                else PULSE_FEEDBACK_GRACE_SECONDS
            )
            if now - state["pulse_sim_anchor"] < pulse_grace_seconds:
                pulse_state = "initial"

            if pulse_state == "correct":
                if state["pulse_hold_started"] is None:
                    state["pulse_hold_started"] = now

                held_seconds = now - state["pulse_hold_started"]
                remaining_seconds = max(0.0, PULSE_HOLD_SECONDS - held_seconds)
                state["pulse_notice"] = (
                    f"Correct finger position; hold for "
                    f"{remaining_seconds:.1f} more seconds."
                )
                next_error = False

                if held_seconds >= PULSE_HOLD_SECONDS:
                    enter_step(PULSE_STEP + 1)
                    return
            else:
                # Incorrect or missing readings immediately reset the hold.
                state["pulse_hold_started"] = None
                next_error = pulse_state == "wrong"
                if pulse_state == "unconfigured":
                    state["pulse_notice"] = (
                        "Pulse sensor is not configured; set "
                        "PULSE_FSR_THRESHOLD after wiring it."
                    )
                elif pulse_state == "unavailable":
                    state["pulse_notice"] = "Waiting for live pulse FSR readings."
                elif pulse_state == "initial":
                    state["pulse_notice"] = "Waiting for pulse-sensor readings."
                else:
                    state["pulse_notice"] = "Move your fingers to the correct position."

            # Until a fresh pulse reading arrives, neither outcome is valid.
            if pulse_state in ("initial", "unavailable", "unconfigured"):
                next_error = False
                next_correct = False
            else:
                next_correct = pulse_state == "correct"

            icon_state_changed = next_correct != state["pulse_correct"]
            error_state_changed = next_error != state["pulse_error"]
            state["pulse_correct"] = next_correct

            if error_state_changed or icon_state_changed:
                state["pulse_error"] = next_error
                if next_error:
                    record_error(
                        "pulse",
                        "Wrong Finger Placement",
                        "Incorrect Finger Placement",
                        "Place your index and middle fingers on the side "
                        "of the neck, just beside the windpipe.",
                    )
                else:
                    clear_error("pulse")
                draw_screen.refresh()
            elif not next_error and "pulse_progress" in widgets:
                widgets["pulse_progress"].set_text(state["pulse_notice"])

        # Detect an overdue compression as a BPM issue (not a recoil issue).
        if compression_active and reader.is_live:
            tracker.check_slow_rate(now)

        # Advance timed instructional steps.
        if (
            state["screen"] == "training"
            and state["deadline"] is not None
            and now >= state["deadline"]
        ):
            if state["step"] == RESCUE_BREATH_STEP:
                if state["completed_sets"] < 2:
                    enter_step(COMPRESSION_STEP)
                else:
                    enter_step(RESCUE_BREATH_STEP + 1)
            else:
                enter_step(state["step"] + 1)
            return

        # Advance after 30 completed compressions.
        compression_demo_in_progress = (
            TEST_MODE
            and TEST_COMPRESSION_SCENARIO == "demo"
            and state["completed_sets"] == 0
            and state["sim_anchor"] is not None
            and now - state["sim_anchor"] < TEST_COMPRESSION_DEMO_SECONDS
        )
        if (
            compression_active
            and tracker.count >= TARGET_COMPRESSIONS
            and not compression_demo_in_progress
        ):
            state["completed_sets"] += 1
            enter_step(RESCUE_BREATH_STEP)
            return

        # Update Ready screen.
        if state["screen"] == "ready":
            widgets["status"].set_text(reader.status)
            widgets["connection_detail"].set_text(reader.connection_detail)

            widgets["status"].classes(
                add=("status-connected" if reader.is_live else "status-disconnected"),
                remove=(
                    "status-disconnected" if reader.is_live else "status-connected"
                ),
            )

            widgets["start"].set_enabled(reader.is_live and state["torso"] is not None)

        # Update Training screen.
        elif state["screen"] == "training":

            for key, value in reader.values.items():
                if key in widgets:
                    widgets[key].set_text(
                        str(value) if reader.is_live and value is not None else "--"
                    )

            if compression_active:
                widgets["count"].set_text(
                    f"Recorded: {tracker.count} " f"/ {TARGET_COMPRESSIONS}"
                )

                widgets["bpm"].set_text(
                    f"Estimated rate: " f"{tracker.bpm if tracker.bpm else '--'} BPM"
                )

                # Show one correction at a time. The CompressionTracker already
                # gives priority to hand placement, then depth, then rate.
                # The same chest_compressions.mp4 remains mounted and loops.
                if not reader.is_live:
                    update_error_aware_header(
                        "compression",
                        "Manikin Disconnected",
                        "Live compression feedback is unavailable.",
                        "Reconnect the ESP32 before continuing the exercise.",
                    )
                elif tracker.message in (
                    "Adjust Hand Placement",
                    "Move Hands Toward the Chest",
                ):
                    update_error_aware_header(
                        "compression",
                        "Adjust Hand Placement",
                        "Incorrect Hand Placement",
                        "Keep both hands centered over the lower half of "
                        "the breastbone, moving them up if they are too low.",
                    )
                elif tracker.message == "Press Deeper":
                    update_error_aware_header(
                        "compression",
                        "Press Deeper",
                        "Compression Too Shallow",
                        "Push down at least 2 inches (5 cm), then "
                        "let the chest rise completely.",
                    )
                elif tracker.message == "Speed Up":
                    update_error_aware_header(
                        "compression",
                        "Speed Up",
                        "Compression Rate Too Slow",
                        "Aim for 100–120 compressions per minute, "
                        "keeping an even rhythm.",
                    )
                elif tracker.message == "Slow Down":
                    update_error_aware_header(
                        "compression",
                        "Slow Down",
                        "Compression Rate Too Fast",
                        "Aim for 100–120 compressions per minute with a "
                        "steady, controlled rhythm.",
                    )
                else:
                    update_error_aware_header(
                        "compression",
                        "Perform 30 Chest Compressions",
                        "Press hard and fast with your arms straight, "
                        "allowing full recoil.",
                        status=(
                            "correct"
                            if tracker.pressed or tracker.count > 0
                            else "neutral"
                        ),
                    )

        # Update remote sound state every 0.75 seconds even when the
        # on-screen error stays unchanged. Keeps the DFPlayer watchdog fed.
        sync_error_audio()

    # 20 UI updates per second
    ui.timer(0.05, update_ui)


# --------------------------------------------------
# START WEBSITE
# --------------------------------------------------

if __name__ == "__main__":
    ui.run(
        root=index,
        title="CPR Manikin Trainer",
        favicon="🫀",
        port=8080,
        reload=False,
        show=False,
    )
