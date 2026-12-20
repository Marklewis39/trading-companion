import { useEffect, useState } from "react";
import { applyOpacity, dock, inShell, setOnTop, windowState, type Side } from "../shell";

/** Desktop-window options: where the panel sits, whether it floats above MT5, and how see-through it is. */
export function WindowCard() {
  const [side, setSide] = useState<Side>("right");
  const [onTop, setTop] = useState(() => localStorage.getItem("tc.ontop") !== "0");
  const [opacity, setOpacity] = useState(() => Number(localStorage.getItem("tc.opacity") ?? 1));

  useEffect(() => {
    void windowState().then((s) => s && setSide(s.side));
    void setOnTop(onTop);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!inShell) return null;
  const sides: { id: Side; label: string }[] = [
    { id: "left", label: "Left edge" },
    { id: "right", label: "Right edge" },
    { id: "float", label: "Floating" },
  ];
  return (
    <section className="card stack-s" aria-label="Window">
      <h2>Window</h2>
      <div className="seg" role="radiogroup" aria-label="Where the panel sits">
        {sides.map((s) => (
          <button
            key={s.id}
            role="radio"
            aria-checked={side === s.id}
            className={`btn ${side === s.id ? "btn-primary" : ""}`}
            onClick={() => (setSide(s.id), void dock(s.id))}
          >
            {s.label}
          </button>
        ))}
      </div>
      <label className="check">
        <input
          type="checkbox"
          checked={onTop}
          onChange={(e) => {
            setTop(e.target.checked);
            localStorage.setItem("tc.ontop", e.target.checked ? "1" : "0");
            void setOnTop(e.target.checked);
          }}
        />{" "}
        Keep above other windows (MT5 keeps the keyboard)
      </label>
      <label>
        See-through: {Math.round(opacity * 100)}%
        <input
          type="range"
          min={60}
          max={100}
          value={Math.round(opacity * 100)}
          onChange={(e) => {
            const v = Number(e.target.value) / 100;
            setOpacity(v);
            localStorage.setItem("tc.opacity", String(v));
            applyOpacity(v);
          }}
        />
      </label>
      <p className="small muted">Ctrl+Alt+J shows or hides the panel from anywhere. Drag the top bar to move it.</p>
    </section>
  );
}
