# CPR Manikin UI — Milestone 1

A local **NiceGUI + Python** prototype inspired by the attached CPR training storyboard and its heuristic review feedback.

### Requirements
- Python 3.10+
- VS Code (with Python extension)

### Windows setup (VS Code terminal, PowerShell)
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

If PowerShell blocks activation, skip activation and use:
```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Open **http://localhost:8080** in your browser.

### ESP32 serial connection
- The app currently reads from **COM4** at **115200 baud**.
- Close Arduino Serial Monitor or any other program using COM4 before starting the app.
- The ESP32 must send newline-terminated readings such as `Potentiometer:4095\tFSR1:0\tFSR2:0`.

### Included in milestone 1
- Setup screen with four labeled torso options and a real dropdown control.
- Selection persists until changed by the user.
- Ready screen confirms selected configuration, with a Back/Change torso action.
- Neutral Begin CPR preview (does **not** claim correct performance before sensor input).
- Paused screen with explicit Resume and Restart controls; Escape pauses and Enter resumes.
- No elapsed timer or live mistake count (per team's reviewed prototype decisions).

### Not yet implemented
- Automatic serial-port selection (the app currently uses COM4).
- Automatic torso detection.
- Live CPR depth, rate, or hand-placement feedback.
- Actual training scenario sequence, sounds, or summary/mistake review.

**This is a UI prototype.** It is not a medical training or patient-care tool.
