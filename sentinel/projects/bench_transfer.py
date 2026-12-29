"""Read-only transfer of a stateless simulator draft to the wired bench profile."""

from sentinel.projects.project_store import validate_project
from runtime import _PRECEDENCE, compile_bench_program, parse_stateless_assignment


_INPUT_TARGETS = {"S3.I0": 1, "S3.I1": 2}
_OUTPUT_TARGET = "S2.Q0"


def _profile(project):
    if isinstance(project, dict) and "graph" in project:
        raise ValueError("Grafische Projekte (KOP/FUP/SFC) sind nur im Simulator erlaubt, nicht am Prüfstand.")
    validate_project(project)
    source = project["program"].replace("\r\n", "\n").replace("\r", "\n")
    symbols = project.get("symbols", [])
    (address, mask), steps, evaluate_source = parse_stateless_assignment(source, project["addresses"], symbols)
    inputs = {step for step in steps if isinstance(step, tuple)}
    if len(inputs) > len(_INPUT_TARGETS):
        raise ValueError("Der Prüfstand unterstützt höchstens zwei verwendete Eingänge.")
    signals = {(a, "I", m) for a, m in inputs} | {(address, "Q", mask)}
    names = {(symbol["address"], symbol["port"], 1 << symbol["bit"]): symbol["name"]
             for symbol in symbols}
    channels = [((a, port, m), {"source": f"S{a}.{port}{m.bit_length() - 1}",
                                "name": names.get((a, port, m))})
                for a, port, m in sorted(signals)]
    return steps, channels, evaluate_source


def inspect_project(project):
    """List used physical channels, ordered by station, port and bit."""
    _, channels, _ = _profile(project)
    return [channel for _, channel in channels]


def render_expression(steps, inputs):
    """Render the parsed postfix expression, preserving grouping and references."""
    stack = []
    for step in steps:
        if isinstance(step, (tuple, bool)):
            text = inputs[step] if isinstance(step, tuple) else ("TRUE" if step else "FALSE")
            stack.append((text, 5))
        elif step == "NOT":
            operand, binding = stack.pop()
            stack.append((f"NOT ({operand})" if binding < 4 else f"NOT {operand}", 4))
        else:
            right, right_binding = stack.pop()
            left, left_binding = stack.pop()
            binding = _PRECEDENCE[step]
            if left_binding < binding:
                left = f"({left})"
            if right_binding <= binding:
                right = f"({right})"
            stack.append((f"{left} {step} {right}", binding))
    return stack[0][0]


def prepare_transfer(project, mapping):
    """Require explicit assignments and verify the target ST on all four bench samples."""
    steps, channels, evaluate_source = _profile(project)
    if not isinstance(mapping, dict) or set(mapping) != {channel["source"] for _, channel in channels}:
        raise ValueError("Die Zuordnung muss genau alle verwendeten physischen Quellkanäle enthalten.")

    inputs, used_targets, mapped_channels = {}, set(), []
    for (address, port, mask), channel in channels:
        target = mapping[channel["source"]]
        allowed = _INPUT_TARGETS if port == "I" else (_OUTPUT_TARGET,)
        if not isinstance(target, str) or target not in allowed:
            raise ValueError(f"Ungültiges Prüfstandsziel für {channel['source']}.")
        if target in used_targets:
            raise ValueError(f"Prüfstandsziel {target} ist mehrfach belegt.")
        used_targets.add(target)
        if port == "I":
            inputs[address, mask] = target
        mapped_channels.append({**channel, "target": target})

    program = f"{_OUTPUT_TARGET} := {render_expression(steps, inputs)};"
    evaluate = compile_bench_program(program)
    truth = []
    for sample in range(4):
        words = dict.fromkeys((address for address, _ in inputs), 0)
        for (address, mask), target in inputs.items():
            if sample & _INPUT_TARGETS[target]:
                words[address] |= mask
        command = evaluate(sample)
        if command is not evaluate_source(words):
            raise ValueError("Prüfstandsausdruck weicht vom Simulationsprogramm ab.")
        truth.append({"switch": bool(sample & 1), "feedback": bool(sample & 2), "command": command})
    return {"program": program, "channels": mapped_channels, "truth": truth, "starts_on": truth[0]["command"]}
