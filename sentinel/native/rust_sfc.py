"""Optionale SFC-Schritttabelle für das geprüfte V5-Simulatorprofil."""

from sentinel.languages.sfc import StepTable, scan_plan


def descriptor(active, action, transitions):
    # Pro Schritt nur ein aufgelöstes Eingangssignal, auch bei zwei Zweigen.
    edges = [0, 0]
    for i, (target, (address, mask), negated) in enumerate(transitions):
        edges[i] = address << 24 | negated << 20 | (mask.bit_length() - 1) << 16 | target
    output = 0 if action is None else action[0] << 8 | action[1].bit_length()
    return active, output, *edges


def compile_sfc(plan, addresses, execute):
    """Alle möglichen Zweige in STOP berechnen und vor der Bindung abgleichen."""
    rows = {}
    zeros = dict.fromkeys(addresses, 0)
    for active, (action, transitions) in plan.steps.items():
        source, mask = transitions[0][1] if transitions else (addresses[0], 0)
        args = descriptor(active, action, transitions)
        targets = []
        for word in (0, mask):
            result = execute(*args, word)
            if type(result) is not int or not 0 < result < 1 << 48:
                raise ValueError("Ungültiges Ergebnis für den SFC-Plan.")
            target = result & 65535
            output = result >> 16
            image = zeros.copy()
            if output:
                if not (output & 65535):
                    raise ValueError("Rust-Schritt enthält eine leere SFC-Aktion.")
                image[output >> 16] = output & 65535
            expected = zeros.copy()
            following = scan_plan(plan, active, {source: word}, expected)
            if target != following or image != expected:
                raise ValueError("Rust-Schritt weicht vom SFC-Plan ab.")
            targets.append(target)
        # Nur die Folge-ID hängt vom Pegel ab. Die Aktion des aktuellen
        # Schritts und damit das vollständige Q-Abbild sind für beide gleich.
        rows[active] = source, mask, *targets, image

    return StepTable(rows)
