import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it } from "vitest";
import { Dialog } from "./components/bits";

afterEach(cleanup);

function Ask() {
  const [text, setText] = useState("");
  return (
    <Dialog title="Ask" onClose={() => undefined}>
      <input aria-label="Phrase" value={text} onChange={(e) => setText(e.target.value)} autoFocus />
    </Dialog>
  );
}

it("leaves the keyboard in the text box while the user types", () => {
  render(<Ask />);
  const box = screen.getByLabelText("Phrase");
  expect(document.activeElement).toBe(box);
  for (const text of ["I", "I ", "I u"]) {
    fireEvent.change(box, { target: { value: text } });
    expect(document.activeElement).toBe(box);
  }
});
