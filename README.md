# QCDrivers 🔧

[![pipeline](https://gitlab.com/squad-lab/qcdrivers/badges/main/pipeline.svg?ignore_skipped=true&key_text=pipeline&key_width=60)](https://gitlab.com/squad-lab/qcdrivers/-/pipelines?ref=main)
[![tests](https://gitlab.com/squad-lab/qcdrivers/badges/main/pipeline.svg?job=pytest%3A%20%5B3.13%5D&ignore_skipped=true&key_text=tests&key_width=40)](https://gitlab.com/squad-lab/qcdrivers/-/pipelines?ref=main)
[![coverage](https://gitlab.com/squad-lab/qcdrivers/badges/main/coverage.svg?key_text=coverage&key_width=64)](https://gitlab.com/squad-lab/qcdrivers/-/jobs)
[![latest release](https://gitlab.com/squad-lab/qcdrivers/-/badges/release.svg?key_text=release&key_width=54)](https://gitlab.com/squad-lab/qcdrivers/-/releases)
[![PyPI version](https://img.shields.io/pypi/v/qcdrivers.svg)](https://pypi.org/project/qcdrivers/)

This repository collects and shares QCoDeS drivers that are not available through
[qcodes](https://github.com/microsoft/qcodes) or the
[contrib drivers](https://github.com/QCoDeS/Qcodes_contrib_drivers) repository.
It may also contain proprietary drivers written by lab members of [SQUAD Lab](https://squad-lab.org/), including drivers
developed in collaboration with partner companies.

## Installation

QCDrivers requires Python 3.13 or later and can be installed with either `uv` or `pip`:

```console
uv add qcdrivers
```

```console
pip install qcdrivers
```

## Layout

The drivers are grouped by manufacturer. Hardware-triggered (buffered) sweep
nodes can be found under `buffered/`, where they follow the same grouping.

```
src/qcdrivers
├── basel/          amplifiers, dacs
├── bluefors/       fridges
├── entropy/        adr, heater
├── harvard/        dacs
├── keysight/       dmms, vna
├── qdevil/         qdac2, qswitch
├── rwth/           mux
├── squad/          curry, helpers, mux
├── stanford/       vccs
└── buffered/
    ├── basel/
    ├── keysight/
    ├── qdevil/
    ├── squad/
    └── zurich/
```

Please follow this structure when adding a new driver, using the existing drivers
as a reference. Each package re-exports its public classes and declares `__all__`
to keep imports short and convenient.

## Usage

```python
from qcdrivers.basel.dacs import BaselDac2
from qcdrivers.buffered.keysight import NodeKeysightDMM
from qcdrivers.buffered.qdevil import NodeQDAC2
from qcdrivers.keysight.dmms import Keysight34461A
```

The drivers can be imported directly from their category package, as shown
above. There is no need to import them from their individual module files.

The complete list of parameters for an instrument can be displayed through
QCoDeS:

```python
dac = BaselDac2("dac", address="...")
print(dac.parameters)
```

### QSwitch

The QSwitch driver connects only to the switch. Configure individual lines with
`"ground"` (soft ground, 1 MOhm), `"qdac"` (matching input line), or `"BNC1"` through
`"BNC8"`. Unspecified lines stay unchanged. Bring connected sources to zero
in the measurement script before switching.

```python
from qcdrivers.qdevil import QSwitch

switch = QSwitch("switch", address="ASRL13::INSTR", visalib="@py")
switch.configuration({1: "qdac", 2: "BNC1", 3: "ground"})
saved = switch.configuration()
switch.route([1, 2], "ground")
switch.float([1, 2])
switch.configuration(saved)
switch.close()
```

Configuration values can also be sequences: `[]` floats a line, and `["qdac", "BNC1"]`
connects both taps. Lines sharing a BNC are electrically connected. Reading the
configuration returns all 24 lines, each with a list of named taps. Numeric taps
0..9 remain accepted as input; BNC connections are always returned as `"BNC1"`
through `"BNC8"`. Closing the driver releases the connection and leaves the relays
unchanged.

Use `switch.float(5)` or `switch.float({5, 6})` to disconnect selected lines from
QDAC, all BNCs, and soft ground. Other lines stay unchanged.

`connect()` and `breakout()` add their selected signal connection and remove soft
ground; other signal connections remain. Use `configuration()` or `route()` to
replace all connections on selected lines. High-level relay methods enforce the
40-BNC-relay limit and split long commands. State replacements open removed
connections before closing new ones. Floating lines appear as empty lists in
both `configuration` and `overview`.

`switch.arrange(lines=..., breakouts=...)` saves all line and BNC aliases in the
snapshot metadata under `lines` and `breakouts`. Together with `configuration`
and the named `overview`, this records which sample line was connected to each
named BNC. Routing commands keep the snapshot caches consistent, including after
partial configuration writes. A regular `switch.snapshot()` uses the last known
relay state without querying the device; `switch.snapshot(update=True)` rereads
the hardware to include changes made outside this driver.

The cell-based hardware example in `tests/hardware/qswitch_testing.py` uses the
same bondmap as `manual_dot_code_qswitch.py` and checks snapshot readback. The
measurement script verifies routing before acquisition, switches the MFLI output
off while changing contacts, and parks the setup on failure or interruption.

### Buffered nodes

A buffered node wraps a QCoDeS instrument and provides the interface used by a
Qanary buffered sweep: `register_sweep`, `register_dependent`, `run_sweep`,
`fetch`, `abort`, and `toplevel`.

Import buffered nodes from their manufacturer package, for example
`qcdrivers.buffered.qdevil` or `qcdrivers.buffered.keysight`.

## Development

To set up a local development environment, clone the repository and install the
development dependencies with `uv`:

```console
git clone https://gitlab.com/squad-lab/qcdrivers
cd qcdrivers
uv sync --extra dev
uv run pre-commit install
```

| Task | Command |
| ---- | ------- |
| Run the tests | `uv run pytest` |
| Lint (+ import sorting) | `uv run ruff check .` |
| Format | `uv run ruff format .` |

## Contributing

To contribute to the repository, please follow the directory structure above and
open a merge request. Drivers should be well documented and, where possible,
tested without hardware before submission. Please see the
[contributing guide](CONTRIBUTING.md) for the complete development and submission
process. Everyone is welcome to report bugs or request features by opening an
[issue](https://gitlab.com/squad-lab/qcdrivers/-/issues).
