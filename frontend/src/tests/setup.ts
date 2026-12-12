import { afterEach, beforeEach, expect, vi } from "vitest";
import { useAuthStore } from "@/lib/auth-store";
import { useWorkspaceStore } from "@/lib/workspace-store";

interface DomMatchers<R = unknown> {
  toBeChecked(): R;
  toBeDisabled(): R;
  toHaveFocus(): R;
  toHaveTextContent(expected: string | RegExp): R;
  toHaveValue(expected: string | number | string[] | null): R;
  toHaveAttribute(name: string, expected?: string | RegExp): R;
}

declare module "vitest" {
  // eslint-disable-next-line @typescript-eslint/no-empty-object-type
  interface Assertion<T> extends DomMatchers<T> {}
  // eslint-disable-next-line @typescript-eslint/no-empty-object-type
  interface AsymmetricMatchersContaining extends DomMatchers {}
}

function asElement(received: unknown, matcherName: string): Element {
  if (!(received instanceof Element)) {
    throw new Error(`${matcherName}: expected a DOM Element, received ${String(received)}`);
  }
  return received;
}

const FIELDSET_DISABLEABLE_TAGS = new Set(["BUTTON", "INPUT", "SELECT", "TEXTAREA", "FIELDSET"]);

function isDisabledByFieldset(element: Element): boolean {
  if (!FIELDSET_DISABLEABLE_TAGS.has(element.tagName)) return false;
  let ancestor = element.parentElement;
  while (ancestor) {
    if (ancestor.tagName === "FIELDSET" && ancestor.hasAttribute("disabled")) {
      const firstLegend = Array.from(ancestor.children).find((child) => child.tagName === "LEGEND");
      if (!firstLegend || !firstLegend.contains(element)) {
        return true;
      }
    }
    ancestor = ancestor.parentElement;
  }
  return false;
}

function normalizeText(value: string): string {
  return value.replace(/\s+/g, " ").trim();
}

function matchesPattern(actual: string, pattern: RegExp): boolean {
  const stateless =
    pattern.flags.includes("g") || pattern.flags.includes("y")
      ? new RegExp(pattern.source, pattern.flags.replace(/[gy]/g, ""))
      : pattern;
  return stateless.test(actual);
}

expect.extend({
  toBeChecked(received: unknown) {
    const element = asElement(received, "toBeChecked");
    const nativeInput =
      element instanceof HTMLInputElement && ["checkbox", "radio"].includes(element.type)
        ? element
        : null;
    const role = element.getAttribute("role");
    const ariaChecked = element.getAttribute("aria-checked");
    if (
      !nativeInput &&
      (!["checkbox", "radio", "switch"].includes(role ?? "") || ariaChecked === null)
    ) {
      throw new Error("toBeChecked: expected a checkbox, radio, or switch control");
    }
    const checked = nativeInput?.checked ?? ariaChecked === "true";
    return {
      pass: checked,
      message: () =>
        checked
          ? "expected element not to be checked"
          : "expected element to be checked",
    };
  },
  toBeDisabled(received: unknown) {
    const element = asElement(received, "toBeDisabled");
    const hasDisabledProp = "disabled" in element && Boolean((element as HTMLButtonElement).disabled);
    const hasDisabledAttr = element.hasAttribute("disabled");
    const pass = hasDisabledProp || hasDisabledAttr || isDisabledByFieldset(element);
    return {
      pass,
      message: () =>
        pass
          ? `expected element not to be disabled`
          : `expected element <${element.tagName.toLowerCase()}> to be disabled`,
    };
  },
  toHaveFocus(received: unknown) {
    const element = asElement(received, "toHaveFocus");
    const pass = element.ownerDocument.activeElement === element;
    return {
      pass,
      message: () =>
        pass
          ? `expected element not to have focus`
          : `expected element <${element.tagName.toLowerCase()}> to have focus`,
    };
  },
  toHaveTextContent(received: unknown, expected: string | RegExp) {
    const element = asElement(received, "toHaveTextContent");
    const actual = normalizeText(element.textContent ?? "");
    const pass =
      expected instanceof RegExp
        ? matchesPattern(actual, expected)
        : actual.includes(normalizeText(expected));
    return {
      pass,
      message: () =>
        pass
          ? `expected element text ${JSON.stringify(actual)} not to match ${String(expected)}`
          : `expected element text ${JSON.stringify(actual)} to match ${String(expected)}`,
    };
  },
  toHaveValue(received: unknown, expected: string | number | string[] | null) {
    const element = asElement(received, "toHaveValue");
    let actual: string | number | string[] | null = null;
    if (element instanceof HTMLSelectElement && element.multiple) {
      actual = Array.from(element.selectedOptions).map((opt) => opt.value);
    } else if (element instanceof HTMLInputElement && element.type === "number") {
      actual = element.value === "" ? null : typeof expected === "number" ? Number(element.value) : element.value;
    } else if ("value" in element) {
      actual = String((element as HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement).value);
    }
    const pass = Array.isArray(expected) && Array.isArray(actual)
      ? actual.length === expected.length && actual.every((item, index) => item === expected[index])
      : actual === expected;
    return {
      pass,
      message: () =>
        pass
          ? `expected element value ${JSON.stringify(actual)} not to equal ${JSON.stringify(expected)}`
          : `expected element value ${JSON.stringify(actual)} to equal ${JSON.stringify(expected)}`,
    };
  },
  toHaveAttribute(received: unknown, name: string, expected?: string | RegExp) {
    const element = asElement(received, "toHaveAttribute");
    const hasAttr = element.hasAttribute(name);
    if (expected === undefined) {
      return {
        pass: hasAttr,
        message: () =>
          hasAttr
            ? `expected element not to have attribute ${name}`
            : `expected element to have attribute ${name}`,
      };
    }
    const actual = element.getAttribute(name);
    const pass =
      hasAttr &&
      actual !== null &&
      (expected instanceof RegExp ? matchesPattern(actual, expected) : actual === expected);
    return {
      pass,
      message: () =>
        pass
          ? `expected attribute ${name}=${JSON.stringify(actual)} not to match ${String(expected)}`
          : `expected attribute ${name}=${JSON.stringify(actual)} to match ${String(expected)}`,
    };
  },
});

// Mock BroadcastChannel for JSDOM environment
class MockBroadcastChannel {
  name: string;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  static channels = new Map<string, Set<MockBroadcastChannel>>();

  constructor(name: string) {
    this.name = name;
    if (!MockBroadcastChannel.channels.has(name)) {
      MockBroadcastChannel.channels.set(name, new Set());
    }
    MockBroadcastChannel.channels.get(name)!.add(this);
  }

  postMessage(message: unknown) {
    const peers = MockBroadcastChannel.channels.get(this.name);
    if (peers) {
      peers.forEach((peer) => {
        if (peer !== this && peer.onmessage) {
          peer.onmessage(new MessageEvent("message", { data: message }));
        }
      });
    }
  }

  addEventListener(event: string, listener: (ev: MessageEvent) => void) {
    if (event === "message") {
      this.onmessage = listener;
    }
  }

  removeEventListener(event: string) {
    if (event === "message") {
      this.onmessage = null;
    }
  }

  close() {
    const peers = MockBroadcastChannel.channels.get(this.name);
    if (peers) {
      peers.delete(this);
    }
  }
}

// Polyfill window.BroadcastChannel
if (typeof window !== "undefined") {
  (window as unknown as { BroadcastChannel: typeof MockBroadcastChannel }).BroadcastChannel =
    MockBroadcastChannel;
}

// Polyfill navigator.locks
if (typeof navigator !== "undefined" && !("locks" in navigator)) {
  const activeLocks = new Set<string>();

  Object.defineProperty(navigator, "locks", {
    value: {
      request: async (
        name: string,
        callback: (lock: { name: string }) => Promise<unknown>
      ) => {
        while (activeLocks.has(name)) {
          await new Promise((r) => setTimeout(r, 10));
        }
        activeLocks.add(name);
        try {
          return await callback({ name });
        } finally {
          activeLocks.delete(name);
        }
      },
    },
    writable: true,
  });
}

beforeEach(() => {
  useAuthStore.getState().clearSession();
  useWorkspaceStore.getState().clear();
  vi.clearAllMocks();
});

afterEach(() => {
  useAuthStore.getState().clearSession();
  useWorkspaceStore.getState().clear();
});
