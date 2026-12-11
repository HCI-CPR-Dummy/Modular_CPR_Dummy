# CPR Manikin UI

A **NiceGUI + Python** training interface designed for a modular, sensor-equipped CPR manikin prototype. The application provides guided CPR practice, visual feedback, an optional AED workflow, audio alerts for errors and moving to next steps, and an end-of-session training summary.

The site can run in **Test Mode** without hardware or in **Live Mode** with the ESP32 and manikin sensors connected.

> **Prototype disclaimer:** This is an educational engineering prototype, not a certified CPR training system, medical device, or tool for use in a real emergency. Its thresholds and scenarios are project-specific and have not been clinically validated.

## Requirements

- Python 3.10+
- VS Code with the Python extension (recommended)
- Python packages: `nicegui` and `pyserial` (install from `requirements.txt` if provided)
- A modern web browser
- **For Live Mode only:** Sensor-equipped modular manikin, mini-USB cable

## Windows setup (VS Code / PowerShell)

Open a terminal in the project folder and run:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

If your folder does not contain a `requirements.txt`, install the two Python packages directly:

```powershell
python -m pip install nicegui pyserial
```

If PowerShell blocks environment activation, you can use the virtual environment directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Open **http://localhost:8080** in your browser. Keep the terminal running while using the site.

## Project structure

```text
CPR-Manikin-UI/
├── main.py
├── requirements.txt
├── README.md
└── media/
    ├── shake_shoulders.mp4
    ├── check_pulse.jpg
    ├── listen_for_breathing.mp4
    ├── remove_clothing.jpg
    ├── aed_pad_placement.png
    ├── interlock_fingers.png
    ├── body_position.mp4
    ├── chest_compressions.mp4
    ├── rescue_breaths.mp4
    ├── grey_circle.png
    ├── green_checkmark.png
    └── pulse_error_x.png
```

The list shows the folder structure of the project. Keep the `media` folder alongside `main.py`. It holds the files for images and videos. When a file is missing, the interface displays a placeholder where supported.

## Running the application

Open `main.py` and choose the operating mode near the top:

```python
TEST_MODE = True   # Automated demonstration; no physical manikin required
# TEST_MODE = False  # Real ESP32 sensor input and DFPlayer output
```

### Test Mode (`TEST_MODE = True`)

- The Ready screen shows **Manikin Disconnected** for approximately **3 seconds**, followed by **Manikin Connected**.
- Select **Small torso (without foam)** or **Large torso (with foam)** from the dropdown and manually click **Start training** (or press Enter).
- Instruction screens advance automatically; sensor-based demonstrations cycle through their neutral, incorrect, and correct feedback screens. Demonstration scenes are configured for **10 seconds** each.
- **Pause/Resume**, the optional **AED** button, and **Mistake Review** remain interactive.
- No ESP32 connection is opened and no sounds are played in Test Mode.

### Live Mode (`TEST_MODE = False`)

- Connect the ESP32
 - Upload the compatible Arduino firmware if not already on ESP32.
- In `main.py`, confirm that the serial settings match your computer:

  ```python
  PORT = "COM4"
  BAUD_RATE = 115200
  ```

- Close any other application using the same COM port.
- Start the Python application, wait for the connected status, select a torso, and begin training.
- Real sensor readings determine pulse-placement feedback, compression detection, depth/hand-position checks, and AED pad contact.

The serial port and torso selection are **not detected automatically**. If your ESP32 appears on another COM port, update `PORT` accordingly.

## Training flow

The main pathway guides the trainee through:

1. **Check for Responsiveness** — timed instruction and demonstration.
2. **Check for Pulse** — the pulse FSR must detect correct finger placement for a continuous **5-second hold** in Live Mode.
3. **Check Breathing** — timed instruction and demonstration.
4. **Interlock Your Fingers** — hand setup guidance.
5. **Position Your Body** — straighten the arms and position shoulders above the hands.
6. **Perform 30 Chest Compressions** — compression counter and live performance feedback.
7. **Give Two Rescue Breaths** — timed instruction.
8. Repeat the compression and rescue-breath sequence for a **second set**, then open **Training Summary**.

**Early compression shortcut:** During *Interlock Your Fingers* or *Position Your Body*, one completed compression with acceptable depth and hand placement can automatically open the compression counter. That compression is included in the count.

### Optional AED pathway

The **AED** button appears at the bottom-right of eligible training screens, opposite the Pause button. It is also available on the Paused and Mistake Review screens. It is hidden on the Ready/Start and Summary screens and while already inside the AED pathway.

Selecting AED temporarily interrupts the current screen and opens:

1. **Remove Clothing**
2. **Place AED Pads** — the prototype checks the two FSR pad-contact readings internally.
3. **AED Analysis** — an instructor-guided simulation.
4. **Shock if Advised** — a simulated instruction, not control of a real AED.

The workflow includes on-screen controls to proceed according to the simulated AED prompts or return to CPR. After finishing, the app restores the interrupted screen and its remaining time.

## Feedback and mistake review

During compression practice, the interface tracks progress toward **30 compressions** and provides feedback about:

- **Hand placement** — including torso-specific FSR calibration.
- **Compression depth** — using the linear potentiometer.
- **Compression rate** — the accepted range is **100–120 BPM**, inclusive; the interface displays **Speed Up** or **Slow Down** when outside the range.
- **Pulse finger placement** and **AED pad placement** during their respective steps.

Status indicators use **gray circles** for a neutral/waiting state or when no sensor values are being read, **green checkmarks** for correct feedback, and **red X icons** for errors. The body-position and interlock instruction steps do not show individual sensor error screens.

At the end of training, **Training Summary** displays total session time and the number of **unique mistake types**. Select **Mistake Review** to revisit each distinct recorded error **once**, even if it occurred multiple times. Review mistakes with **Previous**, **Next**, **Back to Summary**, or **Enter** to advance.

## DFPlayer Mini sounds (Live Mode)

The Python app communicates with the ESP32 over the same serial connection used for sensor readings. Compatible Arduino firmware forwards the commands to the DFPlayer Mini and speaker.

| Sound file | Use | Serial command |
| --- | --- | --- |
| `0001.mp3` | Non-BPM errors (for example, wrong pulse/hand placement or insufficient depth) | `SOUND:1` |
| `0002.mp3` | BPM-related errors (too slow or too fast) | `SOUND:2` |
| `0003.mp3` | One-time sound when moving to another training step | `STEP:3` |
| — | Stop the active error sound | `SOUND:0` |

Error sounds repeat while the corresponding error is active and stop when the issue clears or training pauses. **The MP3 files belong on the DFPlayer microSD card, not in the website's `media/` directory.** The exact SD-card folder and indexing behavior must match your Arduino sketch. The website requires ESP32 firmware that understands both `SOUND:` and `STEP:` commands.

## ESP32 serial data format

The ESP32 sends newline-terminated lines containing sensor names and 12-bit ADC values. For example:

```text
Potentiometer:2700\tFSR1:3200\tFSR2:1950\tPulseFSR:600
```

The application recognizes `Potentiometer`, `FSR1`, `FSR2`, and `PulseFSR`. The pulse reading can also arrive separately. The code uses project-calibrated thresholds, including separate **Small** and **Big** torso ranges.

## Controls

| Control | Action |
| --- | --- |
| Torso dropdown | Choose Small or Big torso before starting |
| **Start training** / **Enter** on Ready screen | Begin the session |
| **Pause** / **Esc** during training | Pause the current step and its timer |
| **Resume training** / **Enter** while paused | Continue from where training stopped |
| **AED** | Open the optional AED sequence and then return to the interrupted screen |
| **Restart training** | Reset the session and return to Ready |
| **End training and See summary** | End early from the Paused screen |
| **Mistake Review** | Review unique errors from the completed session |
| **Previous / Next / Enter** during review | Navigate recorded mistakes |

## Troubleshooting

- **Start is disabled:** Wait until the connection indicator shows connected, and select a torso from the dropdown.
- **ESP32 will not connect:** Verify the COM port, USB cable, firmware baud rate (**115200**), and that Arduino Serial Monitor is closed.
- **Pulse check does not advance in Live Mode:** Confirm that `PulseFSR` readings are being sent and that the pulse sensor crosses the configured threshold for the required hold time.
- **No DFPlayer audio:** Check the speaker, DFPlayer power, microSD card, track indexing, and compatible ESP32 firmware. Test `SOUND:1` and `STEP:3` directly through Serial Monitor before launching the website.
- **Missing images or videos:** Confirm the asset filenames and that the `media` directory is in the same folder as `main.py`.
- **Remote demonstration:** Use Test Mode for an interactive, hardware-free walkthrough. `http://localhost:8080` is a local address, not a publicly accessible hosted link.

## Current limitations

- Serial port is configured manually (`COM4` by default).
- Torso size must be selected manually.
- Sensor thresholds are prototype calibrations and may need adjustment for another manikin or wiring setup.
- AED analysis/shock is simulated and instructor-guided; it does not read heart rhythm or trigger a real shock.
- The application has not been validated as a clinical or certified CPR assessment system.
