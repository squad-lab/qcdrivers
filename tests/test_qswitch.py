"""QSwitch routing tests without hardware."""

import ast
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from qcodes.instrument import Instrument

from qcdrivers.qdevil import QSwitch
from qcdrivers.qdevil.qswitch import qswitch as driver
from qcdrivers.qdevil.qswitch.qswitch import (
    channel_list_to_state,
    state_to_compressed_list,
)


@pytest.fixture
def switch(monkeypatch):
    state = {(line, 0) for line in range(1, 25)}
    transitions = []
    errors = []
    settings = {"aut": "off", "beep:stat": "off"}
    resource = MagicMock()
    resource.resource_name = "ASRL13::INSTR"

    def write(command):
        if len(command) > 127:
            errors.append('-100,"Command too long"')
            return len(command)
        if command == "*rst":
            state.clear()
            state.update((line, 0) for line in range(1, 25))
            settings["aut"] = "off"
            transitions.append(state.copy())
            return len(command)
        operation, encoded = command.split(" ", 1)
        if operation in settings:
            settings[operation] = encoded
            return len(command)
        relays = set(channel_list_to_state(encoded))
        if operation == "clos":
            target = state | relays
        elif operation == "open":
            target = state - relays
        else:
            raise AssertionError(command)
        if sum(1 <= tap <= 8 for _, tap in target) > 40:
            errors.append('-100,"Too many BNC relays"')
            return len(command)
        state.clear()
        state.update(target)
        transitions.append(state.copy())
        return len(command)

    def query(command):
        if command == "*IDN?":
            return "QDevil,QSwitch,test,1.3"
        if command == "stat?":
            return state_to_compressed_list(sorted(state))
        if command == "*opc?":
            return "1"
        if command == "all?":
            return errors.pop(0) if errors else '0,"No error"'
        if command[:-1] in settings:
            return settings[command[:-1]]
        raise AssertionError(command)

    resource.write.side_effect = write
    resource.query.side_effect = query
    factory = MagicMock()
    factory.return_value.open_resource.return_value = resource
    monkeypatch.setattr(driver.visa, "ResourceManager", factory)
    monkeypatch.setattr(driver, "sleep_s", lambda seconds: None)
    instrument = QSwitch("test_qswitch", resource.resource_name, visalib="@py")
    yield instrument, state, transitions, factory, resource
    instrument.close()


def test_connect_only_opens_the_qswitch(switch):
    instrument, _, transitions, factory, resource = switch
    factory.assert_called_once_with("@py")
    factory.return_value.open_resource.assert_called_once_with(resource.resource_name)
    assert transitions == []
    resource.write.assert_not_called()
    assert instrument.IDN() == {
        "vendor": "QDevil",
        "model": "QSwitch",
        "serial": "test",
        "firmware": "1.3",
    }
    assert instrument.configuration() == {line: ["ground"] for line in range(1, 25)}


@pytest.mark.parametrize("line", range(1, 25))
@pytest.mark.parametrize(
    ("destination", "tap"),
    [("ground", 0), ("qdac", 9), (0, 0), (9, 9)]
    + [(f"BNC{bnc}", bnc) for bnc in range(1, 9)]
    + [(bnc, bnc) for bnc in range(1, 9)],
)
def test_channel_mapping_matches_documented_relay_addresses(
    switch, line, destination, tap
):
    instrument, state, _, _, resource = switch
    instrument.configuration({line: []})
    resource.reset_mock()

    instrument.route(line, destination)

    resource.write.assert_called_once_with(f"clos (@{line}!{tap})")
    assert state == {(number, 0) for number in range(1, 25) if number != line} | {
        (line, tap)
    }
    expected = {0: "ground", 9: "qdac"}.get(tap, f"BNC{tap}")
    assert instrument.configuration()[line] == [expected]


@pytest.mark.parametrize("lines", [[1, True], [1, 1.0], [24, 24.0]])
def test_route_rejects_invalid_lines_before_deduplicating(switch, lines):
    instrument, _, _, _, resource = switch
    with pytest.raises(ValueError, match="Line"):
        instrument.route(lines, "qdac")
    resource.write.assert_not_called()


def test_configuration_preserves_other_lines_and_breaks_before_making(switch):
    instrument, state, transitions, _, _ = switch
    instrument.configuration({1: "qdac", 2: "BNC3"})

    assert state == {(1, 9), (2, 3)} | {(line, 0) for line in range(3, 25)}
    assert all(
        not ({(1, 0), (1, 9)} <= intermediate)
        and not ({(2, 0), (2, 3)} <= intermediate)
        for intermediate in transitions
    )


def test_route_accepts_single_and_multiple_lines(switch):
    instrument, _, _, _, _ = switch
    instrument.route(1, "qdac")
    instrument.route([2, 3], "BNC8")
    instrument.route(2, "ground")

    config = instrument.configuration()
    assert config[1] == ["qdac"]
    assert config[2] == ["ground"]
    assert config[3] == ["BNC8"]


@pytest.mark.parametrize(
    ("lines", "floated"),
    [
        (5, {5}),
        ([5, 6], {5, 6}),
        ({5, 6}, {5, 6}),
        (range(1, 25), set(range(1, 25))),
    ],
)
def test_float_opens_all_connections_only_on_selected_lines(switch, lines, floated):
    instrument, state, _, _, resource = switch
    instrument.configuration(
        {5: ["ground", "qdac", "BNC1", "BNC2"], 6: ["qdac", "BNC3"], 7: "BNC4"}
    )
    expected = {relay for relay in state if relay[0] not in floated}
    resource.reset_mock()

    instrument.float(lines)

    assert state == expected
    config = instrument.configuration()
    assert all(config[line] == [] for line in floated)
    assert resource.write.call_args_list
    assert all(
        call.args[0].startswith("open ") for call in resource.write.call_args_list
    )


def test_saved_configuration_restores_floating_and_multiple_connections(switch):
    instrument, state, _, _, _ = switch
    instrument.configuration({1: ["qdac", "BNC2"], 2: []})
    saved = instrument.configuration()
    assert saved[1] == ["BNC2", "qdac"]
    assert saved[2] == []

    instrument.route([1, 2], "ground")
    instrument.configuration(saved)
    assert instrument.configuration() == saved
    assert (1, 0) not in state
    assert not any(line == 2 for line, _ in state)


@pytest.mark.parametrize(
    "config",
    [
        {0: "ground"},
        {25: "ground"},
        {True: "ground"},
        {"1": "ground"},
        {1: "unknown"},
        {1: "BNC0"},
        {1: "BNC9"},
        {1: "BNC10"},
        {1: "BNC01"},
        {1: "BNC"},
        {1: -1},
        {1: 10},
        {1: True},
        {1: None},
        {1: ["qdac", []]},
        {1: "qdac", 2: "invalid"},
    ],
)
def test_invalid_configuration_does_not_change_relays(switch, config):
    instrument, _, transitions, _, resource = switch
    with pytest.raises(ValueError):
        instrument.configuration(config)
    assert transitions == []
    resource.write.assert_not_called()


def test_failed_switch_is_reported(switch, monkeypatch):
    instrument, _, _, _, _ = switch
    with monkeypatch.context() as patch:
        patch.setattr(instrument, "open_relays", lambda *args: None)
        patch.setattr(instrument, "close_relays", lambda *args: None)
        with pytest.raises(RuntimeError, match="relay state"):
            instrument.route(1, "qdac")


def test_close_releases_only_this_connection_without_switching(switch):
    instrument, _, transitions, _, resource = switch
    name = instrument.name
    instrument.close()
    instrument.close()
    resource.close.assert_called_once_with()
    resource.write.assert_not_called()
    assert not Instrument.exist(name)
    assert transitions == []


def test_native_parameters_and_configuration_share_one_snapshot(switch):
    instrument, _, _, _, _ = switch
    names = {
        "state",
        "closed_relays",
        "auto_save",
        "error_indicator",
        "overview",
        "configuration",
    }
    assert names <= instrument.parameters.keys()
    assert all(instrument.parameters[name].instrument is instrument for name in names)
    instrument.route(1, "qdac")
    snapshot = instrument.snapshot(update=True)
    assert names <= snapshot["parameters"].keys()
    assert snapshot["parameters"]["configuration"]["value"][1] == ["qdac"]


def test_arrange_saves_copies_of_all_aliases_without_switching(switch):
    instrument, _, _, _, resource = switch
    lines = {"uO1": 15, "uO2": 5}
    breakouts = {"MFLI_in": 1, "MFLI_out": 2}
    resource.reset_mock()

    instrument.arrange(lines=lines, breakouts=breakouts)
    lines["uO1"] = 1
    breakouts["MFLI_in"] = 8
    instrument.arrange(lines={"dO1": 17})

    metadata = instrument.snapshot()["metadata"]
    assert metadata["lines"]["uO1"] == 15
    assert metadata["lines"]["uO2"] == 5
    assert metadata["lines"]["dO1"] == 17
    assert metadata["lines"]["15"] == 15
    assert metadata["breakouts"]["MFLI_in"] == 1
    assert metadata["breakouts"]["MFLI_out"] == 2
    resource.write.assert_not_called()
    resource.query.assert_not_called()


@pytest.mark.parametrize(
    "operation",
    [
        "breakout",
        "connect",
        "ground",
        "float",
        "configuration",
        "state",
        "closed_relays",
        "reset",
        "close_relay",
        "open_relay",
        "state_force_update",
    ],
)
def test_cached_snapshot_matches_relays_after_each_routing_api(switch, operation):
    instrument, state, _, _, resource = switch
    instrument.configuration({5: ["qdac", "BNC1"], 15: "BNC2"})
    instrument.snapshot(update=True)
    actions = {
        "breakout": lambda: instrument.breakout("17", "1"),
        "connect": lambda: instrument.connect("17"),
        "ground": lambda: instrument.ground(["5", "15"]),
        "float": lambda: instrument.float([5, 15]),
        "configuration": lambda: instrument.configuration({5: "ground", 15: "BNC3"}),
        "state": lambda: instrument.state("(@1!0:24!0)"),
        "closed_relays": lambda: instrument.closed_relays([(3, 8)]),
        "reset": instrument.reset,
        "close_relay": lambda: instrument.close_relay(17, 3),
        "open_relay": lambda: instrument.open_relay(5, 1),
        "state_force_update": instrument.state_force_update,
    }
    if operation == "state_force_update":
        state.clear()
        state.add((7, 4))
    actions[operation]()
    resource.reset_mock()

    snapshot = instrument.snapshot()

    expected = {
        line: [
            {0: "ground", 9: "qdac"}.get(tap, f"BNC{tap}")
            for number, tap in sorted(state)
            if number == line
        ]
        for line in range(1, 25)
    }
    assert snapshot["parameters"]["configuration"]["value"] == expected
    assert snapshot["parameters"]["configuration"]["raw_value"] == expected
    assert set(channel_list_to_state(snapshot["parameters"]["state"]["value"])) == state
    resource.write.assert_not_called()
    resource.query.assert_not_called()


def test_json_snapshot_traces_each_ohmic_pair_to_line_and_named_bnc(switch):
    instrument, _, _, _, resource = switch
    ohmics = {"uO1": 15, "uO2": 5, "dO1": 17, "dO2": 3}
    instrument.arrange(lines=ohmics, breakouts={"MFLI_in": 1, "MFLI_out": 2})
    instrument.overview()
    instrument.configuration()

    for ohmic_in, ohmic_out in (("uO1", "uO2"), ("dO1", "dO2"), ("uO1", "dO2")):
        instrument.ground(list(ohmics))
        instrument.breakout(ohmic_in, "MFLI_in")
        instrument.breakout(ohmic_out, "MFLI_out")
        resource.reset_mock()

        saved = json.loads(json.dumps(instrument.snapshot()))

        overview = saved["parameters"]["overview"]["value"]
        configuration = saved["parameters"]["configuration"]["value"]
        for name, connection, bnc in (
            (ohmic_in, "MFLI_in", 1),
            (ohmic_out, "MFLI_out", 2),
        ):
            line = saved["metadata"]["lines"][name]
            assert line == ohmics[name]
            assert saved["metadata"]["breakouts"][connection] == bnc
            assert overview[name] == [f"breakout {connection}"]
            assert configuration[str(line)] == [f"BNC{bnc}"]
        resource.query.assert_not_called()


def test_arrange_updates_snapshot_names_without_changing_relays(switch):
    instrument, _, _, _, resource = switch
    instrument.breakout("15", "1")
    instrument.overview()
    resource.reset_mock()

    instrument.arrange(lines={"contact": 15}, breakouts={"meter": 1})
    snapshot = instrument.snapshot(update=False)

    assert snapshot["parameters"]["overview"]["value"]["contact"] == ["breakout meter"]
    resource.write.assert_not_called()
    resource.query.assert_not_called()


def test_snapshot_update_true_reads_external_relay_changes(switch):
    instrument, state, _, _, resource = switch
    instrument.arrange(lines={"contact": 15}, breakouts={"meter": 1})
    instrument.snapshot()
    state.clear()
    state.add((15, 1))
    resource.reset_mock()

    cached = instrument.snapshot(update=False)
    assert cached["parameters"]["configuration"]["value"][15] == ["ground"]
    resource.query.assert_not_called()

    updated = instrument.snapshot(update=True)
    assert updated["parameters"]["configuration"]["value"][15] == ["BNC1"]
    assert updated["parameters"]["overview"]["value"]["contact"] == ["breakout meter"]
    assert any(query.args[0] == "stat?" for query in resource.query.call_args_list)


def test_native_settings_reset_and_named_routing_are_available_directly(switch):
    instrument, _, _, _, _ = switch
    instrument.auto_save("off")
    instrument.error_indicator("on")
    assert instrument.auto_save() == "off"
    assert instrument.error_indicator() == "on"

    instrument.arrange(lines={"contact": 5}, breakouts={"meter": 2})
    instrument.breakout("contact", "meter")
    assert instrument.configuration()[5] == ["BNC2"]
    assert instrument.overview()["contact"] == ["breakout meter"]

    instrument.reset()
    assert instrument.configuration() == {line: ["ground"] for line in range(1, 25)}


def test_close_deregisters_instrument_even_if_transport_close_fails(switch):
    instrument, _, _, _, resource = switch
    name = instrument.name
    resource.close.side_effect = OSError("close failed")
    with pytest.raises(OSError, match="close failed"):
        instrument.close()
    assert not Instrument.exist(name)


def test_udp_identification_and_connection_cleanup(monkeypatch):
    connection = MagicMock()
    socket_factory = MagicMock(return_value=connection)
    manager = MagicMock(side_effect=AssertionError("UDP must not open VISA"))
    monkeypatch.setattr(driver.socket, "socket", socket_factory)
    monkeypatch.setattr(driver.visa, "ResourceManager", manager)
    replies = {"*IDN?": "QDevil,QSwitch,udp_test,2.0", "stat?": "(@1!0:24!0)"}
    monkeypatch.setattr(QSwitch, "ask", lambda self, command: replies[command])

    instrument = QSwitch("test_qswitch_udp", "192.0.2.1")
    try:
        socket_factory.assert_called_once_with(
            driver.socket.AF_INET, driver.socket.SOCK_DGRAM
        )
        connection.settimeout.assert_called_once_with(2)
        manager.assert_not_called()
        assert instrument.IDN()["serial"] == "udp_test"
        assert instrument.configuration() == {line: ["ground"] for line in range(1, 25)}
        instrument.close()
        instrument.close()
        connection.close.assert_called_once_with()
        assert not Instrument.exist("test_qswitch_udp")
    finally:
        instrument.close()


def test_bnc_limit_is_checked_before_opening_any_relays(switch):
    instrument, state, _, _, resource = switch
    before = state.copy()
    with pytest.raises(ValueError, match="40"):
        instrument.configuration({line: ["BNC1", "BNC2"] for line in range(1, 22)})
    resource.write.assert_not_called()
    assert state == before


def test_bnc_limit_includes_unchanged_lines(switch):
    instrument, state, _, _, resource = switch
    instrument.configuration({line: ["BNC1", "BNC2"] for line in range(1, 21)})
    before = state.copy()
    resource.reset_mock()

    with pytest.raises(ValueError, match="40"):
        instrument.configuration({21: "BNC1"})
    resource.write.assert_not_called()
    assert state == before


def test_qdac_and_ground_do_not_count_towards_bnc_limit(switch):
    instrument, state, _, _, _ = switch
    instrument.configuration({line: ["qdac", "BNC1", "BNC2"] for line in range(1, 21)})
    assert sum(1 <= tap <= 8 for _, tap in state) == 40
    assert {(line, 9) for line in range(1, 21)} <= state
    assert {(line, 0) for line in range(21, 25)} <= state


def test_long_open_and_close_commands_are_split(switch):
    instrument, _, _, _, resource = switch
    config = {
        line: [f"BNC{(line - 1) % 8 + 1}", f"BNC{(line + 2) % 8 + 1}"]
        for line in range(1, 17)
    }
    instrument.configuration(config)
    actual = instrument.configuration()
    assert all(actual[line] == sorted(taps) for line, taps in config.items())
    assert all(actual[line] == ["ground"] for line in range(17, 25))

    instrument.route(range(1, 17), "ground")
    assert instrument.configuration() == {line: ["ground"] for line in range(1, 25)}
    commands = [call.args[0] for call in resource.write.call_args_list]
    assert all(len(command) + 1 <= 127 for command in commands)


def test_switching_at_bnc_limit_opens_old_connections_first(switch):
    instrument, state, transitions, _, _ = switch
    instrument.configuration({line: ["BNC1", "BNC2"] for line in range(1, 21)})
    transitions.clear()

    instrument.configuration({line: ["BNC3", "BNC4"] for line in range(1, 21)})
    assert {(line, tap) for line in range(1, 21) for tap in (3, 4)} <= state
    assert all(
        not any(tap in (1, 2) for _, tap in intermediate)
        or not any(tap in (3, 4) for _, tap in intermediate)
        for intermediate in transitions
    )
    assert all(
        sum(1 <= tap <= 8 for _, tap in intermediate) <= 40
        for intermediate in transitions
    )


@pytest.mark.parametrize(
    "encoded",
    [
        "(@0!1)",
        "(@25!1)",
        "(@1!10)",
        "(@24!0:1!0)",
        "(@1!0:2!1)",
        "(@1!0)junk",
        "(@1!0,,2!0)",
    ],
)
def test_invalid_state_strings_are_rejected_before_switching(switch, encoded):
    instrument, _, _, _, resource = switch
    with pytest.raises(ValueError):
        instrument.state(encoded)
    resource.write.assert_not_called()


@pytest.mark.parametrize("api", ["close_relays", "closed_relays", "state"])
def test_native_apis_enforce_bnc_limit_before_writing(switch, api):
    instrument, _, _, _, resource = switch
    target = [(line, tap) for line in range(1, 22) for tap in (1, 2)]
    value = state_to_compressed_list(target) if api == "state" else target
    with pytest.raises(ValueError, match="40"):
        getattr(instrument, api)(value)
    resource.write.assert_not_called()


@pytest.mark.parametrize("api", ["close_relays", "open_relays"])
@pytest.mark.parametrize(
    "relay", [(0, 1), (25, 1), (1, 10), (True, 1), (1, False), (1,), "19"]
)
def test_native_relay_apis_validate_addresses(switch, api, relay):
    instrument, _, _, _, resource = switch
    with pytest.raises(ValueError):
        getattr(instrument, api)([relay])
    resource.write.assert_not_called()


def test_native_state_switches_at_limit_without_exceeding_command_length(switch):
    instrument, state, transitions, _, resource = switch
    instrument.close_relays([(line, tap) for line in range(1, 21) for tap in (1, 2)])
    transitions.clear()
    resource.reset_mock()
    target = {(line, tap) for line in range(1, 21) for tap in (0, 3, 4, 9)}

    instrument.state(state_to_compressed_list(sorted(target)))

    assert state == target
    assert all(
        sum(1 <= tap <= 8 for _, tap in intermediate) <= 40
        for intermediate in transitions
    )
    assert all(len(call.args[0]) + 1 <= 127 for call in resource.write.call_args_list)


@pytest.mark.parametrize(
    "aliases",
    [
        {"lines": {"valid": 1}, "breakouts": {"invalid": 9}},
        {"lines": {"bad": 25}},
        {"lines": {"bad": True}},
        {"lines": {"": 1}},
        {"breakouts": []},
    ],
)
def test_invalid_arrangements_do_not_change_names_or_relays(switch, aliases):
    instrument, _, _, _, resource = switch
    original = json.loads(json.dumps(instrument.metadata))
    with pytest.raises(ValueError):
        instrument.arrange(**aliases)
    assert instrument.metadata == original
    resource.write.assert_not_called()


def test_partial_io_failure_refreshes_cached_relay_state(switch):
    instrument, state, _, _, resource = switch
    instrument.configuration({1: "BNC1"})
    write = resource.write.side_effect

    def fail_close(command):
        if command.startswith("clos "):
            raise OSError("relay transfer failed")
        return write(command)

    resource.write.side_effect = fail_close
    with pytest.raises(ValueError, match="relay transfer failed"):
        instrument.state("(@1!2)")

    snapshot = instrument.snapshot(update=False)
    assert set(channel_list_to_state(snapshot["parameters"]["state"]["value"])) == state
    assert state == set()
    assert all(
        value == []
        for value in snapshot["parameters"]["configuration"]["value"].values()
    )
    assert all(
        value == [] for value in snapshot["parameters"]["overview"]["value"].values()
    )


def test_initialize_sets_debug_settings_explicitly(switch):
    instrument, _, _, _, _ = switch
    instrument.auto_save("on")
    instrument.initialize()
    assert instrument.auto_save() == "off"
    assert instrument.error_indicator() == "on"
    assert instrument.configuration() == {line: ["ground"] for line in range(1, 25)}


def test_failed_identification_closes_the_transport_and_deregisters(monkeypatch):
    resource = MagicMock()
    resource.query.return_value = "Other,WrongModel,test,1.3"
    manager = MagicMock()
    manager.return_value.open_resource.return_value = resource
    monkeypatch.setattr(driver.visa, "ResourceManager", manager)

    with pytest.raises(ValueError, match="Unknown model"):
        QSwitch("test_qswitch_invalid", "ASRL13::INSTR")

    resource.close.assert_called_once_with()
    assert not Instrument.exist("test_qswitch_invalid")


def test_reset_io_failure_recovers_actual_relay_state(switch):
    instrument, state, _, _, resource = switch
    instrument.configuration({1: "qdac", 2: "BNC1"})
    write = resource.write.side_effect

    def fail_after_reset(command):
        result = write(command)
        if command == "*rst":
            raise OSError("reset acknowledgement lost")
        return result

    resource.write.side_effect = fail_after_reset
    with pytest.raises(ValueError, match="acknowledgement lost"):
        instrument.reset()
    assert state == {(line, 0) for line in range(1, 25)}
    assert instrument.snapshot(update=False)["parameters"]["configuration"][
        "value"
    ] == {line: ["ground"] for line in range(1, 25)}


def test_read_failure_invalidates_caches_until_hardware_is_read_again(switch):
    instrument, _, _, _, resource = switch
    query = resource.query.side_effect
    resource.query.side_effect = lambda command: (
        "invalid state" if command == "stat?" else query(command)
    )
    with pytest.raises(ValueError):
        instrument.state_force_update()
    assert not instrument.state.cache.valid
    assert not instrument.configuration.cache.valid
    instrument.snapshot(update=False)
    assert not instrument.state.cache.valid
    assert not instrument.configuration.cache.valid
    resource.query.side_effect = query
    instrument.snapshot(update=True)
    assert instrument.state.cache.valid
    assert instrument.configuration.cache.valid


@pytest.mark.parametrize(
    ("ohmic_in", "ohmic_out"),
    [
        (first, second)
        for first in ("uO1", "uO2", "dO1", "dO2")
        for second in ("uO1", "uO2", "dO1", "dO2")
        if first != second
    ],
)
def test_named_ohmic_routing_preserves_gates_and_snapshot(switch, ohmic_in, ohmic_out):
    instrument, state, _, _, _ = switch
    ohmics = {"uO1": 15, "uO2": 5, "dO1": 17, "dO2": 3}
    gates = {
        f"gate_{line}": line for line in range(1, 25) if line not in ohmics.values()
    }
    instrument.arrange(
        lines={**gates, **ohmics}, breakouts={"MFLI_in": 1, "MFLI_out": 2}
    )
    instrument.connect(list(gates))
    # Start with existing BNC connections so unused ohmics must be disconnected.
    instrument.configuration({line: "BNC3" for line in ohmics.values()})

    instrument.ground(list(ohmics))
    instrument.breakout(ohmic_in, "MFLI_in")
    instrument.breakout(ohmic_out, "MFLI_out")

    expected = {(line, 9) for line in gates.values()} | {
        (line, 0) for name, line in ohmics.items() if name not in (ohmic_in, ohmic_out)
    }
    expected.update({(ohmics[ohmic_in], 1), (ohmics[ohmic_out], 2)})
    assert state == expected
    saved = json.loads(json.dumps(instrument.snapshot()))
    assert saved["metadata"]["lines"][ohmic_in] == ohmics[ohmic_in]
    assert saved["metadata"]["lines"][ohmic_out] == ohmics[ohmic_out]
    assert saved["metadata"]["breakouts"]["MFLI_in"] == 1
    assert saved["metadata"]["breakouts"]["MFLI_out"] == 2
    assert saved["parameters"]["overview"]["value"][ohmic_in] == ["breakout MFLI_in"]
    assert saved["parameters"]["overview"]["value"][ohmic_out] == ["breakout MFLI_out"]
    assert saved["parameters"]["configuration"]["value"] == {
        str(line): [
            {0: "ground", 9: "qdac"}.get(tap, f"BNC{tap}")
            for number, tap in sorted(expected)
            if number == line
        ]
        for line in range(1, 25)
    }


def test_hardware_example_runs_against_the_simulated_switch_only(switch):
    instrument, state, _, _, _ = switch
    path = Path(__file__).parent / "hardware/qswitch_testing.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    # Inject the already simulated instrument; no hardware constructor is imported.
    tree.body = [
        node
        for node in tree.body
        if not (isinstance(node, ast.ImportFrom) and node.module == "qcdrivers.qdevil")
    ]
    namespace = {
        "__name__": "simulated_hardware_example",
        "QSwitch": lambda **kwargs: instrument,
    }

    exec(compile(tree, str(path), "exec"), namespace)

    assert state == {(line, 0) for line in range(1, 25)}
    assert namespace["snapshot"]["metadata"]["lines"]["uO1"] == 15
