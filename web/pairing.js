(function (global) {
  "use strict";

  const HASH_PREFIX = "#pair=";

  function tokenFromLocation() {
    const hash = global.location.hash;
    if (!hash.startsWith(HASH_PREFIX)) return "";

    try {
      return decodeURIComponent(hash.slice(HASH_PREFIX.length));
    } catch {
      return "";
    }
  }

  function clearHash() {
    const { pathname, search } = global.location;
    try {
      global.history.replaceState(
        global.history.state,
        "",
        pathname + search,
      );
    } catch {
      // The exchange below still works if history is unavailable.
    }
  }

  async function consume() {
    const token = tokenFromLocation();
    if (!token) return { paired: false };

    // Remove the token from the address bar before exchanging it.
    clearHash();

    const response = await fetch("/api/pair", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify({ token }),
      cache: "no-store",
    });

    let payload = null;
    try {
      payload = await response.json();
    } catch {
      // The status code still tells us whether pairing worked.
    }

    if (!response.ok) {
      const message =
        response.status === 401
          ? "This QR code is expired or was already used. Enter the PIN instead."
          : payload?.error || `Could not pair this device (${response.status}).`;
      throw new Error(message);
    }

    return { paired: true, payload };
  }

  global.LanShelfPairing = Object.freeze({
    consume,
    tokenFromLocation,
  });
})(window);