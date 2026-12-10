import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// Async queries (findBy*, waitFor) default to 1s, which a fully parallel run with coverage can
// exceed on a loaded machine. The assertions are unchanged; only the wait is longer.
configure({ asyncUtilTimeout: 4000 });

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  window.sessionStorage.clear();
  document.documentElement.className = "";
});
