// Optional: mount at #logic-builder in a host that loads this script.
(() => {
  "use strict";

  function readAddresses(raw) {
    const text = raw.trim();
    if (!text) return [];
    const parts = text.split(/\s*,\s*|\s+/);
    if (!parts.every((part) => /^[0-9]+$/.test(part))) return null;
    const addresses = parts.map(Number);
    return addresses.every((address) => address <= 125 && address !== 2)
      && new Set(addresses).size === addresses.length ? addresses : null;
  }

  function mount() {
    const root = document.getElementById("logic-builder");
    const addressesField = document.getElementById("addresses");
    const editor = document.getElementById("editor");
    const mode = document.getElementById("mode");
    if (!root || !addressesField || !editor || !mode) return;

    function element(tag, text) {
      const node = document.createElement(tag);
      if (text) node.textContent = text;
      return node;
    }

    function option(value, text) {
      const node = element("option", text);
      node.value = value;
      return node;
    }

    function label(text, control) {
      const node = element("label", text + " ");
      node.append(control);
      return node;
    }

    function port(title, prefix) {
      const group = element("fieldset");
      const station = element("select");
      const bit = element("select");
      for (let i = 0; i < 16; i++) bit.append(option(String(i), prefix + i));
      group.append(element("legend", title), label("Station", station), " ", label("Bit", bit));
      controls.append(group);
      return {
        station,
        reference(addresses) {
          return addresses?.some((address) => String(address) === station.value)
            && /^(?:[0-9]|1[0-5])$/.test(bit.value) ? `S${station.value}.${prefix}${bit.value}` : null;
        },
      };
    }

    const operators = new Map([
      ["AND", "beide wahr"], ["OR", "mindestens einer wahr"], ["XOR", "genau einer wahr"],
    ]);
    const controls = element("div");
    controls.className = "actions";
    const a = port("Eingang A", "I");
    const b = port("Eingang B", "I");
    const gate = element("fieldset");
    const operator = element("select");
    for (const [name, meaning] of operators) operator.append(option(name, `${name} – ${meaning}`));
    const invert = element("input");
    invert.type = "checkbox";
    gate.append(element("legend", "Verknüpfung"), label("Operator", operator), " ",
      label("Ergebnis umkehren (NOT)", invert));
    controls.append(gate);
    const q = port("Zielausgang", "Q");
    const ports = [a, b, q];

    function svg(tag, attributes = {}, text) {
      const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
      if (text) node.textContent = text;
      return node;
    }

    const diagram = svg("svg", {
      viewBox: "0 0 392 88", width: "392", role: "img", "aria-label": "Signalfluss",
      style: "display:block;max-width:100%;height:auto",
    });
    const wires = svg("path", {
      d: "M80 20H100V37H119 M80 68H100V51H119 M198 44H218 M290 44H310",
      fill: "none", stroke: "currentColor", "stroke-width": "2",
    });
    function box(x, y, width) {
      const caption = svg("text", {
        x: x + width / 2, y: y + 20, fill: "currentColor",
        "text-anchor": "middle", "font-size": "13",
      });
      diagram.append(svg("rect", {
        x, y, width, height: 30, rx: 5, fill: "none", stroke: "currentColor",
      }), caption);
      return caption;
    }
    diagram.append(wires);
    const [aCaption, bCaption, opCaption, notCaption, qCaption] = [
      box(2, 5, 78), box(2, 53, 78), box(119, 29, 79), box(218, 29, 72), box(310, 29, 80),
    ];
    const preview = element("code");
    const previewLine = element("p", "ST-Vorschau: ");
    previewLine.append(preview);
    const insert = element("button", "ST an Entwurf anhängen");
    insert.type = "button";
    const status = element("p");
    status.setAttribute("role", "status");
    root.append(element("h3", "Logik-Assistent"), controls, diagram, previewLine, insert, status);

    let rawAddresses;
    let addresses;
    let editable;
    const canEdit = () => mode.dataset.mode === "STOP" && !editor.matches(":disabled") && !editor.readOnly;
    function refresh() {
      if (rawAddresses !== addressesField.value) {
        rawAddresses = addressesField.value;
        addresses = readAddresses(rawAddresses);
        for (const { station } of ports) {
          const previous = station.value;
          station.replaceChildren(option("", "Bitte wählen"), ...(addresses ?? []).map(
            (address) => option(String(address), "S" + address)));
          station.value = addresses?.some((address) => String(address) === previous) ? previous : "";
          station.disabled = !addresses?.length;
        }
      }

      const left = a.reference(addresses);
      const right = b.reference(addresses);
      const target = q.reference(addresses);
      const op = operator.value;
      const expression = `${left} ${op} ${right}`;
      const statement = left && right && target && operators.has(op)
        ? `${target} := ${invert.checked ? `NOT (${expression})` : expression};` : "";

      aCaption.textContent = left ?? "Eingang A";
      bCaption.textContent = right ?? "Eingang B";
      opCaption.textContent = op;
      notCaption.textContent = invert.checked ? "NOT" : "→";
      qCaption.textContent = target ?? "Ausgang";
      diagram.setAttribute("aria-label", `${aCaption.textContent} und ${bCaption.textContent} → ${op}`
        + (invert.checked ? " → NOT" : "") + ` → ${qCaption.textContent}`);
      preview.textContent = statement || "—";
      editable = canEdit();
      insert.disabled = !editable || !statement;
      const hint = !addresses ? "Adressliste ungültig."
        : !addresses.length ? "Keine Stationsadressen im Entwurf."
        : !editable ? "Anhängen nur in STOP bei beschreibbarem Editor."
        : !statement ? "Stationen für beide Eingänge und den Zielausgang wählen."
        : "Ändert nur den Editorentwurf.";
      if (status.textContent !== hint) status.textContent = hint;
      return insert.disabled ? "" : statement;
    }

    controls.addEventListener("change", refresh);
    addressesField.addEventListener("input", refresh);
    insert.addEventListener("click", () => {
      const statement = refresh();
      if (!statement) return;
      const draft = editor.value;
      editor.value = draft + (draft && !draft.endsWith("\n") ? "\n" : "") + statement + "\n";
      editor.dispatchEvent(new Event("input", { bubbles: true }));
      status.textContent = "ST-Anweisung an den Entwurf angehängt.";
    });

    const observer = new MutationObserver(() => {
      if (rawAddresses !== addressesField.value || editable !== canEdit()) refresh();
    });
    observer.observe(mode, { attributeFilter: ["data-mode"] });
    observer.observe(editor, { attributeFilter: ["disabled", "readonly"] });
    // app.js sets aria-invalid in updateControls, also after replacing the draft
    // programmatically (load, import, discard), without an addresses input event.
    observer.observe(addressesField, { attributeFilter: ["aria-invalid"] });
    refresh();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount, { once: true });
  } else {
    mount();
  }
})();
