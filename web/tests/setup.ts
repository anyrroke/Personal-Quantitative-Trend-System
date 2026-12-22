import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { setUnauthenticatedHandler } from "../src/api/client";
import { setLang } from "../src/i18n";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  setUnauthenticatedHandler(null);
  window.location.hash = "";
  setLang("zh"); // every test starts in the default language
  localStorage.removeItem("pqp.lang");
});
