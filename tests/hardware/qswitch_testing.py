# %% Execution guard: run the following cells individually.
if __name__ == "__main__":
    raise RuntimeError("Run this hardware example cell by cell.")

# %% Imports and wiring (run this file cell by cell)
from pprint import pprint

from qcdrivers.qdevil import QSwitch

# Only the QSwitch is controlled here. Adapt address and wiring to your setup:
# Fischer-IN: QDAC channels 1..24, wired 1:1.
# Fischer-OUT: sample lines 1..24.
# BNC1: MFLI Current Input; BNC2: MFLI Signal Output.
# Gate and ohmic sample lines are defined in BONDMAP below.
# Bring all connected sources to 0 V before every routing change below.
ADDRESS = "ASRL13::INSTR"

BONDMAP = {
    # Up-Rail
    "uT1": 14,
    "uS1": 13,
    "uB1": 12,
    "uP1": 11,
    "uJ": 10,
    "uP2": 9,
    "uB2": 8,
    "uS2": 7,
    "uT2": 6,
    # Down-Rail
    "dT1": 18,
    "dS1": 19,
    "dB1": 20,
    "dP1": 23,
    "dJ": 22,
    "dP2": 21,
    "dB2": 24,
    "dS2": 1,
    "dT2": 2,
    # Screening Gates
    "mS1": 16,
    "mS2": 4,
    # Ohmics
    "uO1": 15,
    "uO2": 5,
    "dO1": 17,
    "dO2": 3,
}

BNC_Breakout = {"MFLI_in": 1, "MFLI_out": 2}


# %% Create a QSwitch instance and connect to the instrument

switch = QSwitch(name="QSwitch", address=ADDRESS)
switch.arrange(lines=BONDMAP, breakouts=BNC_Breakout)

# %% Complete configuration: key = sample line, value = connection
# "qdac": matching Fischer-IN line; "BNC1".."BNC8": BNC; "ground": 1 MOhm.
# Example: 20 gates, uO1/uO2 on BNC1/BNC2; dO1/dO2 on soft ground.
CONFIG = {
    1: "qdac",
    2: "qdac",
    3: "ground",
    4: "qdac",
    5: "BNC2",  # uO2 -> MFLI Signal Output
    6: "qdac",
    7: "qdac",
    8: "qdac",
    9: "qdac",
    10: "qdac",
    11: "qdac",
    12: "qdac",
    13: "qdac",
    14: "qdac",
    15: "BNC1",  # uO1 -> MFLI Current Input
    16: "qdac",
    17: "ground",
    18: "qdac",
    19: "qdac",
    20: "qdac",
    21: "qdac",
    22: "qdac",
    23: "qdac",
    24: "qdac",
}

# %% Save the current routing before applying the example (no relay changes)

previous_config = switch.configuration()
pprint(previous_config)

# %% Apply all 24 lines and read back the actual relay state

switch.configuration(CONFIG)
pprint(switch.configuration())

# %% Verify a fresh snapshot contains channel names, BNC aliases, and actual routing

snapshot = switch.snapshot(update=True)
assert snapshot["parameters"]["configuration"]["value"] == {
    line: [destination] for line, destination in CONFIG.items()
}
assert snapshot["metadata"]["lines"]["uO1"] == 15
assert snapshot["metadata"]["breakouts"]["MFLI_in"] == 1
assert snapshot["parameters"]["overview"]["value"]["uO1"] == ["breakout MFLI_in"]
pprint(snapshot["parameters"]["overview"]["value"])

# %% Route selected lines; all other lines remain unchanged

switch.route([1, 4], "ground")
pprint(switch.configuration())

# %% Float those lines: disconnect QDAC, BNCs, and soft ground

switch.float([1, 4])
pprint(switch.configuration())

# %% Reconnect those lines to their matching QDAC channels

switch.route([1, 4], "qdac")

# %% Example alternative: exchange the two MFLI contacts
# Both lines are updated together, opening old connections first.
switch.configuration({15: "BNC2", 5: "BNC1"})
pprint(switch.configuration())

# %% Named routing: measure the down rail after clearing the previous ohmics

switch.ground([name for name in BONDMAP if name[1] == "O"])
switch.breakout("dO1", "MFLI_in")
switch.breakout("dO2", "MFLI_out")
pprint(switch.snapshot()["parameters"]["overview"]["value"])

# %% Return to the complete example configuration

switch.configuration(CONFIG)

# %% Optional: restore the routing saved before this example

switch.configuration(previous_config)

# %% Close only this connection; relays stay in their current state

switch.close()
