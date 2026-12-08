import { describe, expect, it } from "vitest";
import { checkAuth, consoleRefusal, isPublicPath } from "../lib/auth";

const basic = (user: string, pass: string) => `Basic ${Buffer.from(`${user}:${pass}`).toString("base64")}`;

describe("console password", () => {
  it("asks for the password when it is missing or wrong", () => {
    expect(checkAuth("/cases", null, "s3cret", true)).toBe("challenge");
    expect(checkAuth("/cases", basic("officer", "nope"), "s3cret", true)).toBe("challenge");
  });

  it("lets the right password in, whatever the user name", () => {
    expect(checkAuth("/cases", basic("officer", "s3cret"), "s3cret", true)).toBe("ok");
    expect(checkAuth("/", basic("", "s3cret"), "s3cret", true)).toBe("ok");
  });

  it("keeps resident and site-manager pages open", () => {
    for (const p of ["/s/A", "/plan/A", "/api/report", "/_next/static/x.js", "/maplibre/worker.js", "/favicon.ico",
      "/offline/basemap/style.json", "/offline/basemap/tiles/14/11507/7236.pbf"]) {
      expect(isPublicPath(p)).toBe(true);
      expect(checkAuth(p, null, "s3cret", true)).toBe("ok");
    }
    expect(isPublicPath("/report-dust")).toBe(true);
    expect(isPublicPath("/sites/A")).toBe(false);
    expect(isPublicPath("/officer")).toBe(false);
  });

  it("opens a site's QR code, which only points at its public page, so it can be printed from any phone", () => {
    expect(isPublicPath("/api/qr/D")).toBe(true);
    expect(isPublicPath("/api/qr/D/x")).toBe(false);
  });

  it("keeps residents' photos and the report inbox behind the password", () => {
    for (const p of ["/api/photos/12", "/api/report/photo/12", "/resident-reports"]) {
      expect(isPublicPath(p)).toBe(false);
      expect(checkAuth(p, null, "s3cret", true)).toBe("challenge");
    }
  });

  it("keeps officers' outcomes and their photos behind the password, but not the offline helper script", () => {
    for (const p of ["/api/inspections", "/api/inspection-photos/12", "/officer", "/officer/print"]) {
      expect(isPublicPath(p)).toBe(false);
      expect(checkAuth(p, null, "s3cret", true)).toBe("challenge");
    }
    expect(isPublicPath("/officer-sw.js")).toBe(true);
    expect(isPublicPath("/officer-sw.js.map")).toBe(false);
  });

  it("refuses to run unprotected in production", () => {
    expect(checkAuth("/cases", null, undefined, true)).toBe("misconfigured");
    expect(checkAuth("/s/A", null, undefined, true)).toBe("ok");
  });

  it("stays open in development when no password is set", () => {
    expect(checkAuth("/cases", null, undefined, false)).toBe("ok");
  });

  it("keeps photos, case files and officers' outcomes behind the password, checked by the route too", () => {
    process.env.DUSTTRACE_PASSWORD = "s3cret";
    for (const p of ["/api/photos/7", "/api/site-photos/12", "/api/cases/142", "/api/inspections"]) {
      expect(isPublicPath(p)).toBe(false);
      const asked = consoleRefusal(new Request(`http://localhost${p}`));
      expect(asked?.status).toBe(401);
      expect(asked?.headers.get("WWW-Authenticate")).toContain("Basic");
      expect(consoleRefusal(new Request(`http://localhost${p}`, { headers: { authorization: basic("x", "s3cret") } }))).toBeNull();
    }
    delete process.env.DUSTTRACE_PASSWORD;
  });
});
