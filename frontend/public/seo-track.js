(function () {
  try {
    var script = document.currentScript || document.querySelector("script[data-seo-page]");
    var page = (script && script.getAttribute("data-seo-page")) || "";
    if (!page) return;
    var qs = new URLSearchParams(location.search);
    var src = (qs.get("utm_source") || qs.get("from") || "").trim().slice(0, 64);
    var isExt = function (r) {
      if (!r) return false;
      try {
        var h = new URL(r).hostname.toLowerCase().replace(/^\[|\]$/g, "");
        var cur = location.hostname.toLowerCase().replace(/^\[|\]$/g, "");
        if (!h || h === cur || h === "meteo.weishenai.cn" || h === "localhost" || h === "127.0.0.1" || h === "49.51.229.109") return false;
        if (h.indexOf(".") < 0 || /\.(local|internal|lan|localhost)$/.test(h)) return false;
        if (/^\d{1,3}(\.\d{1,3}){3}$/.test(h) || h.indexOf(":") >= 0) return false;
        return true;
      } catch (e) {
        return false;
      }
    };
    var rawRef = (document.referrer || "").trim().slice(0, 512);
    var ref = isExt(rawRef) ? rawRef : "";
    var lp = page;
    try {
      var prev = JSON.parse(sessionStorage.getItem("qc_attr_v1") || "null");
      var prevLp = ((prev && prev.landing_page) || "").trim().toLowerCase().slice(0, 64);
      if (src || ref) {
        lp = prevLp || page;
        sessionStorage.setItem("qc_attr_v1", JSON.stringify({ source: src, referrer: ref, landing_page: lp }));
      } else if (prev) {
        src = (prev.source || "").trim().slice(0, 64);
        ref = isExt(prev.referrer || "") ? prev.referrer : "";
        lp = prevLp || page;
        if (!prevLp) sessionStorage.setItem("qc_attr_v1", JSON.stringify({ source: src, referrer: ref, landing_page: lp }));
      } else {
        sessionStorage.setItem("qc_attr_v1", JSON.stringify({ source: "", referrer: "", landing_page: page }));
      }
      var now = Date.now(), ttl = 30 * 86400 * 1000;
      var ft = JSON.parse(localStorage.getItem("qc_first_touch_v1") || "null");
      var validFt = ft && typeof ft.ts === "number" && (now - ft.ts) <= ttl;
      if (!validFt) {
        localStorage.setItem("qc_first_touch_v1", JSON.stringify({ source: src, referrer: ref, landing_page: lp, ts: now }));
      } else if (!(ft.source || "").trim() && !isExt(ft.referrer || "") && (src || ref)) {
        localStorage.setItem("qc_first_touch_v1", JSON.stringify({ source: src, referrer: ref, landing_page: lp || ft.landing_page || page, ts: now }));
      } else if (!(ft.landing_page || "").trim()) {
        localStorage.setItem("qc_first_touch_v1", JSON.stringify({ source: (ft.source || "").trim().slice(0, 64), referrer: isExt(ft.referrer || "") ? ft.referrer : "", landing_page: lp, ts: ft.ts }));
      }
    } catch (e) {}
    var body = JSON.stringify({ page: page, referrer: ref, source: src, screen_width: window.innerWidth });
    if (navigator.sendBeacon) {
      navigator.sendBeacon("/api/analytics/pv", new Blob([body], { type: "text/plain;charset=UTF-8" }));
    } else if (window.fetch) {
      fetch("/api/analytics/pv", { method: "POST", body: body, keepalive: true }).catch(function () {});
    }
  } catch (e) {}
})();
