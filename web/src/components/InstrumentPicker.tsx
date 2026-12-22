import { useState, type FormEvent } from "react";
import { navigate } from "../state/router";
import { tr } from "../i18n";

export function InstrumentPicker({
  page,
  current,
}: {
  page: string;
  current: string | null;
}) {
  const [value, setValue] = useState(current ?? "");
  function submit(e: FormEvent): void {
    e.preventDefault();
    const v = value.trim();
    if (v) navigate(page, v);
  }
  return (
    <form
      className="picker"
      onSubmit={submit}
      aria-label={tr("选择标的", "Choose instrument")}
    >
      <label>
        {tr("标的 ID", "Instrument ID")}
        <input
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder={tr("例如 标的 id", "e.g. instrument id")}
        />
      </label>
      <button type="submit">{tr("打开", "Open")}</button>
    </form>
  );
}
