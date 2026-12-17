import { beforeEach, describe, expect, it } from "vitest";
import { consumeLoginError } from "../../../lib/auth/loginError";

describe("consumeLoginError", () => {
  beforeEach(() => window.history.replaceState(null, "", "/login"));

  it("says nothing while the URL carries no error", () => {
    expect(consumeLoginError()).toBe("");
  });

  it.each([
    ["oidc_expired", "Your sign-in attempt expired. Please start again."],
    ["something_else", "Could not sign in. Please try again."],
  ])("explains %s once and drops it from the URL", (code, message) => {
    window.history.replaceState(null, "", `/login?auth_error=${code}&return_to=%2Fshows`);

    expect(consumeLoginError()).toBe(message);
    expect(window.location.search).toBe("?return_to=%2Fshows");
    expect(consumeLoginError()).toBe("");
  });
});
