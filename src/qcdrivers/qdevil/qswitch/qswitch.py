# driver taken from contrib driver with some add on methods: https://github.com/QCoDeS/Qcodes_contrib_drivers/blob/main/src/qcodes_contrib_drivers/drivers/QDevil/QSwitch.py

import itertools
import re
import socket
from collections.abc import Iterable, Mapping
from time import sleep as sleep_s
from typing import Dict, List, Optional, Sequence, Set, Tuple, Union, Unpack

import pyvisa as visa
from packaging.version import parse
from pyvisa.errors import VisaIOError
from qcodes.instrument import Instrument, InstrumentBaseKWArgs
from qcodes.parameters import DelegateParameter
from qcodes.validators import Enum

# Version 1.1.0

State = Sequence[Tuple[int, int]]


def _line_tap_split(input: str) -> Tuple[int, int]:
    pair = [part.strip() for part in input.split("!")]
    if len(pair) != 2:
        raise ValueError(f"Expected channel pair, got {input}")
    if not pair[0].isdecimal():
        raise ValueError(f"Expected channel, got {pair[0]}")
    if not pair[1].isdecimal():
        raise ValueError(f"Expected channel, got {pair[1]}")
    line, tap = int(pair[0]), int(pair[1])
    if not 1 <= line <= relay_lines or not 0 <= tap <= relays_per_line:
        raise ValueError(f"Invalid relay address {input}")
    return line, tap


def channel_list_to_state(channel_list: str) -> State:
    channel_list = channel_list.strip()
    outer = re.fullmatch(r"\(@([0-9,:! ]*)\)", channel_list)
    result: List[Tuple[int, int]] = []
    if len(channel_list) == 0:
        return result
    elif not outer:
        raise ValueError(f"Expected channel list, got {channel_list}")
    if outer[1] == "":
        return result
    sequences = outer[1].split(",")
    for sequence in sequences:
        limits = sequence.split(":")
        if limits == [""]:
            raise ValueError(f"Expected channel sequence, got {limits}")
        line_start, tap_start = _line_tap_split(limits[0])
        line_stop, tap_stop = line_start, tap_start
        if len(limits) == 2:
            line_stop, tap_stop = _line_tap_split(limits[1])
        if len(limits) > 2:
            raise ValueError(f"Expected channel sequence, got {limits}")
        if tap_start != tap_stop:
            raise ValueError(f"Expected same breakout in sequence, got {limits}")
        if line_stop < line_start:
            raise ValueError(f"Expected ascending line sequence, got {limits}")
        for line in range(line_start, line_stop + 1):
            result.append((line, tap_start))
    return result


def state_to_expanded_list(state: State) -> str:
    return "(@" + ",".join([f"{line}!{tap}" for (line, tap) in state]) + ")"


def state_to_compressed_list(state: State) -> str:
    tap_to_line: Dict[int, Set[int]] = dict()
    for line, tap in state:
        tap_to_line.setdefault(tap, set()).add(line)
    taps = list(tap_to_line.keys())
    taps.sort()
    intervals = []
    for tap in taps:
        start_line = None
        end_line = None
        lines = list(tap_to_line[tap])
        lines.sort()
        for line in lines:
            if not start_line:
                start_line = line
                end_line = line
                continue

            if end_line is not None and line == end_line + 1:
                end_line = line
                continue
            if start_line == end_line:
                intervals.append(f"{start_line}!{tap}")
            else:
                intervals.append(f"{start_line}!{tap}:{end_line}!{tap}")
            start_line = line
            end_line = line
        if start_line == end_line:
            intervals.append(f"{start_line}!{tap}")
        else:
            intervals.append(f"{start_line}!{tap}:{end_line}!{tap}")
    return "(@" + ",".join(intervals) + ")"


def expand_channel_list(channel_list: str) -> str:
    return state_to_expanded_list(channel_list_to_state(channel_list))


def compress_channel_list(channel_list: str) -> str:
    return state_to_compressed_list(channel_list_to_state(channel_list))


relay_lines = 24
relays_per_line = 9


def _state_diff(before: State, after: State) -> Tuple[State, State, State]:
    initial = frozenset(before)
    target = frozenset(after)
    return list(target - initial), list(initial - target), list(target)


class QSwitch(Instrument):
    def __init__(
        self,
        name: str,
        address: str,
        visalib: str = "@py",
        **kwargs: "Unpack[InstrumentBaseKWArgs]",
    ) -> None:
        """Connect to a QSwitch

        Args:
            name (str): Name for instrument
            address (str): Address identification string, either a visa identification address (for USB or TCP/IP (fw<=1.3)) or IP address (for UDP (fw>=2.0))
        """
        super().__init__(name, **kwargs)
        try:
            self._check_instrument_name(name)
            if address.count(":") == 0:  # UDP connection for fw 2.0 and above
                self._udp_mode = True
                self._max_udp_writes = 5
                self._max_udp_queries = 5
                self._udp_ip = address
                self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._sock.settimeout(2)  # time_out in seconds
            else:  # VISA (GPIB, ASRL, TCPIP, USB, ...)
                self._udp_mode = False
                self._switch = visa.ResourceManager(visalib).open_resource(address)
                self._set_up_visa()

            self._set_up_debug_settings()
            self._set_up_simple_functions()
            self.connect_message()
            self._check_for_wrong_model()
            self._check_for_incompatiable_firmware()
            self._set_default_names()
            self.state_force_update()
            self.add_parameter(
                name="state",
                label="relays",
                set_cmd=self._set_state,
                get_cmd=self._get_state,
            )
            self.add_parameter(
                name="closed_relays",
                source=self.state,
                set_parser=state_to_compressed_list,
                get_parser=channel_list_to_state,
                parameter_class=DelegateParameter,
                snapshot_value=False,
            )
            self.add_parameter(
                name="auto_save",
                set_cmd="aut {0}".format("{}"),
                get_cmd="aut?",
                get_parser=str,
                vals=Enum("on", "off"),
                snapshot_value=False,
            )
            self.add_parameter(
                name="error_indicator",
                set_cmd="beep:stat {0}".format("{}"),
                get_cmd="beep:stat?",
                get_parser=str,
                vals=Enum("on", "off"),
                snapshot_value=False,
            )

            self.add_parameter(
                name="overview",
                source=self.state,
                get_parser=self._channel_list_to_overview,
                parameter_class=DelegateParameter,
                snapshot_value=True,
            )

            self.add_parameter(
                name="configuration",
                get_cmd=self.get_configuration,
                set_cmd=self.set_configuration,
            )
            self._set_state_raw(self._state)
        except (Exception, KeyboardInterrupt):
            try:
                self.close()
            except Exception:
                pass
            raise

    # -----------------------------------------------------------------------
    # Instrument-wide functions
    # -----------------------------------------------------------------------

    def reset(self) -> None:
        try:
            self.write("*rst")
        except Exception:
            self._recover_state()
            raise
        sleep_s(0.6)
        self.state_force_update()

    def errors(self) -> str:
        """Retrieve and clear all previous errors

        Returns:
            str: Comma separated list of errors or '0, "No error"'
        """
        return self.ask("all?")

    def error(self) -> str:
        """Retrieve next error

        Returns:
            str: The next error or '0, "No error"'
        """
        return self.ask("next?")

    def state_force_update(self) -> None:
        try:
            self._set_state_raw(self.ask("stat?"))
        except Exception:
            for name in ("state", "configuration"):
                if name in self.parameters:
                    self.parameters[name].cache.invalidate()
            raise

    # -----------------------------------------------------------------------
    # Direct manipulation of the relays
    # -----------------------------------------------------------------------

    def close_relays(self, relays: State) -> None:
        currently = channel_list_to_state(self._state)
        union = list(itertools.chain(currently, relays))
        self._effectuate(union)

    def close_relay(self, line: int, tap: int) -> None:
        self.close_relays([(line, tap)])

    def open_relays(self, relays: State) -> None:
        currently = frozenset(channel_list_to_state(self._state))
        subtraction = self._validate_relays(relays)
        self._effectuate(list(currently - subtraction))

    def open_relay(self, line: int, tap: int) -> None:
        self.open_relays([(line, tap)])

    # -----------------------------------------------------------------------
    # Manipulation by name
    # -----------------------------------------------------------------------

    OneOrMore = Union[str, Sequence[str]]

    def ground(self, lines: OneOrMore) -> None:
        connections: List[Tuple[int, int]] = []
        if isinstance(lines, str):
            line = self._to_line(lines)
            self.close_relay(line, 0)
            taps = range(1, relays_per_line + 1)
            connections = list(itertools.zip_longest([], taps, fillvalue=line))
            self.open_relays(connections)
        else:
            numbers = map(self._to_line, lines)
            grounds = list(itertools.zip_longest(numbers, [], fillvalue=0))
            self.close_relays(grounds)
            for tap in range(1, relays_per_line + 1):
                connections += itertools.zip_longest(
                    map(self._to_line, lines), [], fillvalue=tap
                )
            self.open_relays(connections)

    def connect(self, lines: OneOrMore) -> None:
        if isinstance(lines, str):
            self.close_relay(self._to_line(lines), 9)
            self.open_relay(self._to_line(lines), 0)
        else:
            numbers = map(self._to_line, lines)
            pairs = list(itertools.zip_longest(numbers, [], fillvalue=9))
            self.close_relays(pairs)
            numbers = map(self._to_line, lines)
            connections = list(itertools.zip_longest(numbers, [], fillvalue=0))
            self.open_relays(connections)

    def breakout(self, line: str, tap: str) -> None:
        self.close_relay(self._to_line(line), self._to_tap(tap))
        self.open_relay(self._to_line(line), 0)

    def arrange(
        self,
        breakouts: Optional[Dict[str, int]] = None,
        lines: Optional[Dict[str, int]] = None,
    ) -> None:
        """An arrangement of names for lines and breakouts

        Args:
            breakouts (Dict[str, int]): Name/breakout pairs
            lines (Dict[str, int]): Name/line pairs
        """
        for aliases, maximum in ((lines, relay_lines), (breakouts, 8)):
            if aliases is not None:
                if not isinstance(aliases, Mapping) or any(
                    not isinstance(name, str)
                    or not name
                    or type(number) is not int
                    or not 1 <= number <= maximum
                    for name, number in aliases.items()
                ):
                    raise ValueError(
                        f"Aliases must map nonempty names to integers 1..{maximum}."
                    )
        if lines:
            for name, line in lines.items():
                self._line_names[name] = line
        if breakouts:
            for name, tap in breakouts.items():
                self._tap_names[name] = tap
        self.metadata["lines"] = dict(self._line_names)
        self.metadata["breakouts"] = dict(self._tap_names)

    # -----------------------------------------------------------------------
    # Debugging and testing

    def start_recording_scpi(self) -> None:
        """Record all SCPI commands sent to the instrument

        Any previous recordings are removed.  To inspect the SCPI commands sent
        to the instrument, call get_recorded_scpi_commands().
        """
        self._scpi_sent: List[str] = list()
        self._record_commands = True

    def get_recorded_scpi_commands(self) -> List[str]:
        """
        Returns:
            Sequence[str]: SCPI commands sent to the instrument
        """
        commands = self._scpi_sent
        self._scpi_sent = list()
        return commands

    def clear_read_queue(self) -> Sequence[str]:
        """Flush the VISA message queue of the instrument

        Takes at least _message_flush_timeout_ms to carry out.

        Returns:
            Sequence[str]: Messages lingering in queue
        """
        lingering = list()
        original_timeout = self._switch.timeout
        self._switch.timeout = self._message_flush_timeout_ms
        while True:
            try:
                message = self._switch.read()
            except VisaIOError:
                break
            else:
                lingering.append(message)
        self._switch.timeout = original_timeout
        return lingering

    # -----------------------------------------------------------------------
    # Override communication methods to make it possible to check for errors
    # and to record the communication with the instrument.

    def write(self, cmd: str) -> None:
        """Send SCPI command to instrument

        Args:
            cmd (str): SCPI command
        """
        if self._udp_mode:  # UDP (ethernet) commands
            cmd_lower = cmd.lower()
            is_open_close_cmd = (
                cmd_lower.find("clos ", 0, 12) != -1
                or (cmd_lower.find("close ", 0, 12) != -1)
                or (cmd_lower.find("open ", 0, 12) != -1)
            )
            is_rst_cmd = cmd_lower == "*rst"
            counter = 0
            while True:
                self._write(cmd)
                # Check that relay command was well received
                if is_open_close_cmd or is_rst_cmd:
                    if is_open_close_cmd:
                        splitcmd = cmd.split(
                            " "
                        )  # split command name and channel representation
                        reply = self.ask(
                            splitcmd[0] + "? " + splitcmd[1]
                            if len(splitcmd) == 2
                            else ""
                        )  # use the written command as a query to verify state
                        if (len(reply) > 0) and (
                            reply.find("0") == -1
                        ):  # verify that the relays have switched
                            return
                    elif is_rst_cmd:
                        reply = self.ask("clos:stat?")
                        if (
                            reply == "(@1!0:24!0)"
                        ):  # verify that the relays are in the default state
                            return
                    counter += 1
                    if (
                        counter >= self._max_udp_writes
                    ):  # throw error when max attempts is reached
                        raise ValueError(
                            f"QSwitch {self._udp_ip} (UDP): Command check failure [{cmd_lower}] after {self._max_udp_writes} attempts"
                        )
                else:
                    self.ask("*opc?")
                    return
        else:
            try:
                self._write(cmd)
                self.ask("*opc?")
                errors = self._switch.query("all?")
            except Exception as error:
                raise ValueError(f"Error: {repr(error)} after executing {cmd}")
            if errors == '0,"No error"':
                return
            raise ValueError(f"Error: {errors} after executing {cmd}")

    def ask(self, cmd: str) -> str:
        """Send SCPI query to instrument

        Args:
            cmd (str): SCPI query

        Returns:
            str: SCPI answer
        """
        if self._record_commands:
            self._scpi_sent.append(cmd)
        if self._udp_mode:  # UDP (ethernet) queries
            counter = 0
            time_before_next = 0.1
            while True:
                try:
                    # Clear input buffer
                    self._sock.settimeout(0.0001)
                    while True:
                        try:
                            data, _ = self._sock.recvfrom(1024)
                        except Exception:
                            break
                    self._sock.settimeout(2)
                    # Send command
                    self._sock.sendto(f"{cmd}\n".encode(), (self._udp_ip, 5025))
                    sleep_s(0.01)
                    # Wait for response
                    data, _ = self._sock.recvfrom(1024)
                    answer = data.decode().strip()
                    return answer
                except Exception:
                    counter += 1
                    if counter >= self._max_udp_queries:
                        raise ValueError(
                            f"QSwitch {self._udp_ip} (UDP): Query timeout [{cmd}] after {self._max_udp_queries} attempts"
                        )
                    sleep_s(time_before_next)
                    time_before_next += 0.5
        else:
            answer = self._switch.query(cmd)
            return answer

    # -----------------------------------------------------------------------

    def _write(self, cmd: str) -> None:
        if self._record_commands:
            self._scpi_sent.append(cmd)
        if self._udp_mode:
            try:
                self._sock.sendto(f"{cmd}\n".encode(), (self._udp_ip, 5025))
            except Exception as e:
                raise ValueError(
                    f"QSwitch {self._udp_ip} (UDP): Write Error [{cmd}]: {repr(e)}"
                )
        else:
            self._switch.write(cmd)

    def _channel_list_to_configuration(self, channel_list: str) -> dict[int, list[str]]:
        config = {line: [] for line in range(1, relay_lines + 1)}
        names = {0: "ground", 9: "qdac"}
        for line, tap in sorted(channel_list_to_state(channel_list)):
            config[line].append(names.get(tap, f"BNC{tap}"))
        return config

    def _channel_list_to_overview(self, channel_list: str) -> dict[str, List[str]]:
        state = channel_list_to_state(channel_list)
        line_names: dict[int, str] = dict()
        for name, line in self._line_names.items():
            line_names[line] = name
        tap_names: dict[int, str] = dict()
        for name, tap in self._tap_names.items():
            tap_names[tap] = name
        result: dict[str, List[str]] = {
            line_names[line]: [] for line in range(1, relay_lines + 1)
        }
        for line, tap in state:
            line_name = line_names[line]
            if tap == 0:
                result[line_name].append("grounded")
            elif tap == 9:
                result[line_name].append("connected")
            else:
                tap_name = f"breakout {tap_names[tap]}"
                result[line_name].append(tap_name)
        return result

    def _to_line(self, name: str) -> int:
        try:
            return self._line_names[name]
        except KeyError:
            raise ValueError(f'Unknown line "{name}"')

    def _to_tap(self, name: str) -> int:
        try:
            return self._tap_names[name]
        except KeyError:
            raise ValueError(f'Unknown tap "{name}"')

    def _get_state(self) -> str:
        self.state_force_update()
        return self._state

    def _set_state_raw(self, channel_list: str) -> None:
        configuration = self._channel_list_to_configuration(channel_list)
        self._state = channel_list
        if "state" in self.parameters:
            self.state.cache.set(channel_list)
        if "configuration" in self.parameters:
            self.configuration.cache.set(configuration)

    def _set_state(self, channel_list: str) -> None:
        self._effectuate(channel_list_to_state(channel_list))

    def _validate_relays(self, relays: State) -> set[tuple[int, int]]:
        result = set()
        for relay in relays:
            if not isinstance(relay, Sequence) or len(relay) != 2:
                raise ValueError("A relay must contain a line and a tap.")
            line, tap = relay
            if type(line) is not int or not 1 <= line <= relay_lines:
                raise ValueError("Line must be an integer from 1 to 24.")
            if type(tap) is not int or not 0 <= tap <= relays_per_line:
                raise ValueError("Tap must be an integer from 0 to 9.")
            result.add((line, tap))
        return result

    def _effectuate(self, state: State) -> None:
        target = self._validate_relays(state)
        if sum(1 <= tap <= 8 for _, tap in target) > 40:
            raise ValueError("QSwitch supports at most 40 closed BNC relays.")
        currently = channel_list_to_state(self._state)
        positive, negative, total = _state_diff(currently, target)
        try:
            for operation, changes in (("open", negative), ("clos", positive)):
                changes = sorted(changes)
                for start in range(0, len(changes), 20):
                    self.write(
                        f"{operation} {state_to_compressed_list(changes[start : start + 20])}"
                    )
        except Exception:
            self._recover_state()
            raise
        self._set_state_raw(state_to_compressed_list(total))

    def _recover_state(self) -> None:
        """Refresh after an I/O failure without masking the original exception."""
        try:
            self.state_force_update()
        except Exception:
            pass

    def _set_up_debug_settings(self) -> None:
        self._record_commands = False
        self._scpi_sent = list()
        self._message_flush_timeout_ms = 1
        self._round_off = None

    def _set_up_visa(self) -> None:
        # No harm in setting the speed even if the connection is not serial.
        self._switch.write_termination = "\n"
        self._switch.read_termination = "\n"
        self._switch.timeout = 5000
        self._switch.query_delay = 0.01
        self._switch.baud_rate = 9600

    def _check_for_wrong_model(self) -> None:
        model = self.IDN()["model"]
        if model.lower() != "qswitch":
            raise ValueError(
                f"Unknown model {model}. Are you using the right"
                " driver for your instrument?"
            )

    def _check_for_incompatiable_firmware(self) -> None:
        firmware = self.IDN()["firmware"]
        least_compatible_fw = "0.178"
        if parse(firmware) < parse(least_compatible_fw):
            raise ValueError(
                f"Incompatible firmware {firmware}. You need at "
                f"least {least_compatible_fw}"
            )

    def _set_up_simple_functions(self) -> None:
        self.add_function("abort", call_cmd="abor")

    def _set_default_names(self) -> None:
        lines = range(1, relay_lines + 1)
        taps = range(1, relays_per_line)
        self._line_names = dict(zip(map(str, lines), lines))
        self._tap_names = dict(zip(map(str, taps), taps))
        self.arrange()

    def _check_instrument_name(self, name: str) -> None:
        if name.isidentifier():
            return
        raise ValueError(
            f'Instrument name "{name}" is incompatible with QCoDeS parameter '
            "generation (no spaces, punctuation, prepended numbers, etc)"
        )

    # -----------------------------------------------------------------------

    # QCDrivers routing helpers

    def snapshot_base(self, update=None, params_to_skip_update=None) -> dict:
        """Snapshot aliases and the last known routing; update=True rereads hardware."""
        # QCoDeS caches partial configuration writes; snapshots need all lines.
        configuration = self._channel_list_to_configuration(self._state)
        if (
            self.state.cache.valid
            and self.configuration.cache.get(get_if_invalid=False) != configuration
        ):
            self.configuration.cache.set(configuration)
        return super().snapshot_base(
            update=update, params_to_skip_update=params_to_skip_update
        )

    def get_configuration(self) -> dict[int, list[str]]:
        """Read named taps (ground, qdac, BNC1..BNC8); floating lines are empty."""
        return self._channel_list_to_configuration(self.state())

    def set_configuration(self, config: dict) -> None:
        """Update lines using ground, qdac, BNC1..BNC8, or numeric taps 0..9."""
        if not isinstance(config, Mapping):
            raise ValueError("Configuration must map line numbers to destinations.")
        taps = {"ground": 0, "qdac": 9, **{f"BNC{bnc}": bnc for bnc in range(1, 9)}}
        relays = set()
        for line, destinations in config.items():
            if type(line) is not int or not 1 <= line <= 24:
                raise ValueError("Line must be an integer from 1 to 24.")
            if isinstance(destinations, (str, int)):
                destinations = [destinations]
            if not isinstance(destinations, Sequence):
                raise ValueError("Destination must be a tap or a sequence of taps.")
            for destination in destinations:
                tap = (
                    taps.get(destination)
                    if isinstance(destination, str)
                    else destination
                )
                if type(tap) is not int or not 0 <= tap <= 9:
                    raise ValueError(
                        "Use 'ground', 'qdac', 'BNC1'..'BNC8', or an integer tap 0..9."
                    )
                relays.add((line, tap))

        current = set(map(tuple, self.closed_relays()))
        target = {relay for relay in current if relay[0] not in config} | relays
        if sum(1 <= tap <= 8 for _, tap in target) > 40:
            raise ValueError("QSwitch supports at most 40 closed BNC relays.")

        # Open all old connections first; 20 relays fit in a 127-character command.
        for operation, changes in (
            (self.open_relays, current - target),
            (self.close_relays, target - current),
        ):
            changes = sorted(changes)
            for start in range(0, len(changes), 20):
                operation(changes[start : start + 20])
        if set(map(tuple, self.closed_relays())) != target:
            raise RuntimeError("QSwitch relay state does not match the configuration.")

    def route(
        self,
        lines: int | Iterable[int],
        destination: str | int | Sequence[str | int],
    ) -> None:
        """Switch lines to ground, qdac, BNC1..BNC8, or numeric taps 0..9."""
        lines = [lines] if isinstance(lines, int) else list(lines)
        if any(type(line) is not int or not 1 <= line <= 24 for line in lines):
            raise ValueError("Line must be an integer from 1 to 24.")
        self.configuration(dict.fromkeys(lines, destination))

    def float(self, lines: int | Iterable[int] | None = None) -> None:
        """Disconnect selected lines (or all lines if omitted) from every tap."""
        if lines is None:
            lines = range(1, relay_lines + 1)
        self.route(lines, [])

    def initialize(self) -> None:
        """Ground all 24 lines, disable autosave, and enable error indication."""
        self.reset()
        self.auto_save("off")
        self.error_indicator("on")

        self.overview()

    def get_idn(self) -> dict:
        """Read SCPI identification through the active VISA or UDP transport."""
        return super().get_idn()

    def close(self) -> None:
        """Close this QSwitch connection without changing any relays."""
        try:
            for name in ("_switch", "_sock"):
                connection = self.__dict__.get(name)
                if connection is not None:
                    connection.close()
        finally:
            super().close()
