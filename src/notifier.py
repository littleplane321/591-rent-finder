from __future__ import annotations

import html
import json
import logging
import re
import smtplib
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from src.config import AppConfig
from src.models import EvaluatedListing, Listing, RunStats

logger = logging.getLogger(__name__)
TAIPEI_TZ = timezone(timedelta(hours=8))

_ELEVATOR_NEGATIVE_KEYWORDS = ("無電梯", "沒電梯", "非電梯", "爬梯", "爬樓梯")


def is_elevator_building(listing: Listing, min_floors: int = 6) -> bool:
    """Return True only when 591 classifies the listing as an elevator building (shape=2) and text does not state otherwise."""
    del min_floors
    haystack = " ".join([listing.title, *listing.tags])
    if any(neg in haystack for neg in _ELEVATOR_NEGATIVE_KEYWORDS):
        return False
    return bool(listing.is_elevator)


def _normalize_district(name: str) -> str:
    cleaned = name.strip()
    if " " in cleaned:
        match = re.search(r"([^\s]+區)$", cleaned)
        if match:
            cleaned = match.group(1)
        else:
            cleaned = cleaned.split()[-1]
    return cleaned.removesuffix("區")


def _district_label(listing: Listing) -> str:
    norm = _normalize_district(listing.district)
    if norm:
        return f"{norm}區"
    match = re.search(r"(?:台北市|臺北市|新北市)?([^\s市縣]{1,4}區)", listing.full_address)
    if match:
        return match.group(1)
    return "未標示"


_REPORT_FILTER_STYLE = """<style>
  .filter-bar { background:#ffffff; border:1px solid #cbd5e1; border-radius:10px; padding:14px 16px; margin-bottom:16px; }
  .filter-row { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
  .filter-row + .filter-row { margin-top:10px; padding-top:10px; border-top:1px solid #f1f5f9; }
  .filter-label { font-size:13px; font-weight:700; color:#334155; margin-right:4px; }
  .district-chips { display:flex; flex-wrap:wrap; gap:6px; }
  .district-chip { border:1px solid #cbd5e1; background:#f8fafc; color:#334155; border-radius:999px; padding:4px 10px; font-size:12px; cursor:pointer; font-family:inherit; }
  .district-chip:hover { background:#e2e8f0; }
  .district-chip.active { background:#1d4ed8; border-color:#1d4ed8; color:#ffffff; font-weight:700; }
  .price-input { width:115px; padding:5px 8px; border:1px solid #cbd5e1; border-radius:6px; font-size:13px; font-family:inherit; }
  .reset-btn { border:1px solid #cbd5e1; background:#ffffff; color:#475569; border-radius:6px; padding:5px 10px; font-size:12px; cursor:pointer; font-family:inherit; }
  .reset-btn:hover { background:#f1f5f9; }
  .filter-status { margin-left:auto; font-size:13px; color:#475569; }
  .map-toggle-btn { border:1px solid #0f766e; background:#0f766e; color:#ffffff; border-radius:6px; padding:6px 12px; font-size:12px; font-weight:700; cursor:pointer; font-family:inherit; }
  .map-toggle-btn:hover { background:#115e59; }
  .card-map-btn { border:1px solid #cbd5e1; background:#f8fafc; color:#1d4ed8; border-radius:5px; padding:1px 7px; font-size:12px; cursor:pointer; margin-left:6px; font-family:inherit; }
  .card-map-btn:hover { background:#eff6ff; border-color:#93c5fd; }
  .map-panel { background:#ffffff; border:1px solid #cbd5e1; border-radius:10px; padding:14px 16px; margin-bottom:16px; }
  .map-key-box { background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:12px; font-size:13px; color:#334155; }
  .map-key-row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-top:8px; }
  .key-input { flex:1 1 240px; padding:6px 10px; border:1px solid #cbd5e1; border-radius:6px; font-size:13px; font-family:inherit; }
  .map-error { margin-top:8px; padding:8px 12px; border-radius:6px; background:#fef2f2; border:1px solid #fecaca; color:#b91c1c; font-size:13px; }
  .map-toolbar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom:10px; }
  .map-status { font-size:13px; color:#334155; margin-right:auto; }
  .report-map { width:100%; height:480px; border-radius:8px; border:1px solid #cbd5e1; }
  .map-pin { background:#0f172a; color:#ffffff; border:2px solid #ffffff; border-radius:999px; padding:3px 8px; font-size:11px; font-weight:700; box-shadow:0 2px 6px rgba(15,23,42,0.35); white-space:nowrap; cursor:pointer; }
  .map-pin--elevator { background:#1d4ed8; }
  .map-pin--priority { background:#d97706; }
  .map-pin--new { border-color:#ef4444; }
  .map-iw { max-width:300px; max-height:260px; overflow:auto; font-family:'Microsoft JhengHei',Arial,sans-serif; font-size:13px; color:#0f172a; }
  .map-iw-item + .map-iw-item { margin-top:10px; padding-top:10px; border-top:1px solid #e2e8f0; }
  .map-iw-title { font-weight:700; color:#1d4ed8; text-decoration:none; display:block; margin-bottom:3px; }
  .map-iw-price { font-weight:700; color:#dc2626; margin-bottom:2px; }
  .map-iw-meta { color:#475569; font-size:12px; line-height:1.45; }
  .map-iw-gmap { display:inline-block; margin-top:4px; font-size:12px; color:#0f766e; text-decoration:none; }
  .lc { border:1px solid #e2e8f0; border-radius:10px; padding:16px; margin-bottom:14px; background:#ffffff; }
  .lc-p { border:2px solid #f59e0b; }
  .lc-hd { font-size:16px; font-weight:700; line-height:1.4; }
  .lc-link { color:#1d4ed8; text-decoration:none; }
  .lc-price { font-size:18px; font-weight:700; color:#dc2626; margin-top:6px; }
  .lc-unit { font-size:13px; font-weight:400; color:#64748b; }
  .lc-c { color:#0f766e; font-weight:600; margin:6px 0; }
  .lc-cs { color:#475569; font-weight:400; font-size:13px; margin-top:2px; }
  .lc-ce { color:#64748b; font-size:13px; margin:6px 0; }
  .lc-addr { color:#334155; font-size:14px; margin-top:4px; }
  .lc-tags { margin-top:6px; }
  .lc-tag { display:inline-block; background:#f1f5f9; color:#475569; font-size:12px; padding:2px 7px; border-radius:4px; margin-right:4px; margin-top:4px; }
  .b-n { display:inline-block; background:#dc2626; color:#ffffff; font-size:11px; font-weight:700; padding:2px 7px; border-radius:999px; margin-right:6px; letter-spacing:0.5px; }
  .b-p { display:inline-block; background:#fef3c7; color:#92400e; font-size:12px; font-weight:700; padding:2px 8px; border-radius:999px; margin-right:6px; }
  .b-e { display:inline-block; background:#dbeafe; color:#1e40af; font-size:12px; font-weight:700; padding:2px 8px; border-radius:999px; margin-right:6px; }
  .b-d { display:inline-block; background:#dcfce7; color:#166534; font-size:12px; font-weight:700; padding:2px 8px; border-radius:999px; margin-left:8px; }
  .hidden { display:none !important; }
</style>"""

_REPORT_FILTER_SCRIPT = """<script>
(function () {
  var LS_KEY = "rent_finder_gmaps_js_key";
  var allBtn = document.getElementById("filter-district-all");
  var districtBtns = Array.prototype.slice.call(
    document.querySelectorAll('.district-chip[data-district]:not([data-district=""])')
  );
  var minInput = document.getElementById("filter-min-price");
  var maxInput = document.getElementById("filter-max-price");
  var resetBtn = document.getElementById("filter-reset");
  var countEl = document.getElementById("filter-count");
  var emptyEl = document.getElementById("filter-empty");
  var cards = Array.prototype.slice.call(document.querySelectorAll(".listing-card"));
  var sections = Array.prototype.slice.call(document.querySelectorAll(".report-section"));
  var selectedDistricts = new Set();
  var lastVisibleIds = [];

  var toggleMapBtn = document.getElementById("toggle-map-btn");
  var mapPanel = document.getElementById("map-panel");
  var mapKeyBox = document.getElementById("map-key-box");
  var keyInput = document.getElementById("gmaps-key-input");
  var keySaveBtn = document.getElementById("gmaps-key-save");
  var keyClearBtn = document.getElementById("gmaps-key-clear");
  var mapErrorEl = document.getElementById("map-error");
  var mapToolbar = document.getElementById("map-toolbar");
  var mapStatusEl = document.getElementById("map-status");
  var mapFitBtn = document.getElementById("map-fit-btn");
  var mapChangeKeyBtn = document.getElementById("map-change-key-btn");
  var mapEl = document.getElementById("report-map");
  var mapDataEl = document.getElementById("report-map-data");
  var mapData = { destination: null, embedKey: "", listings: {} };
  if (mapDataEl && mapDataEl.textContent) {
    try { mapData = JSON.parse(mapDataEl.textContent); } catch (_) {}
  }

  var mapPromise = null;
  var mapBootstrapped = false;
  var loadedKey = "";
  var mapInstance = null;
  var AdvancedMarkerCtor = null;
  var PinElementCtor = null;
  var LatLngBoundsCtor = null;
  var infoWindow = null;
  var activeMarkers = [];
  var markersByListingId = {};
  var pendingLocateId = null;

  function getStoredKey() {
    try { return (window.localStorage.getItem(LS_KEY) || "").trim(); } catch (_) { return ""; }
  }

  function setStoredKey(val) {
    try {
      if (val) window.localStorage.setItem(LS_KEY, val);
      else window.localStorage.removeItem(LS_KEY);
    } catch (_) {}
  }

  function getEffectiveKey() {
    return getStoredKey() || String(mapData.embedKey || "").trim();
  }

  function showMapError(msg) {
    if (!mapErrorEl) return;
    mapErrorEl.textContent = msg;
    mapErrorEl.classList.remove("hidden");
  }

  function hideMapError() {
    if (!mapErrorEl) return;
    mapErrorEl.textContent = "";
    mapErrorEl.classList.add("hidden");
  }

  function updateMapToggleText() {
    if (!toggleMapBtn || !mapPanel) return;
    var isHidden = mapPanel.classList.contains("hidden");
    toggleMapBtn.textContent = isHidden ? "🗺️ 在 Google 地圖顯示篩選物件" : "🗺️ 收合 Google 地圖";
  }

  function formatShortPrice(price) {
    if (!Number.isFinite(price)) return "";
    if (price >= 10000) {
      var wan = Math.round((price / 10000) * 10) / 10;
      return String(wan) + "萬";
    }
    return String(price);
  }

  function buildPinElement(group) {
    var hasPriority = group.some(function (it) { return it.isPriority; });
    var hasElevator = group.some(function (it) { return it.isElevator; });
    var hasNew = group.some(function (it) { return it.isNew; });
    var minPrice = group.reduce(function (m, it) { return Math.min(m, it.price); }, Infinity);

    var pill = document.createElement("div");
    pill.className = "map-pin";
    if (hasPriority) pill.classList.add("map-pin--priority");
    else if (hasElevator) pill.classList.add("map-pin--elevator");
    if (hasNew) pill.classList.add("map-pin--new");

    var priceLabel = formatShortPrice(minPrice);
    pill.textContent = group.length > 1
      ? String(group.length) + "筆·" + priceLabel + "起"
      : priceLabel;
    return pill;
  }

  function buildInfoWindowDom(group, coords) {
    var root = document.createElement("div");
    root.className = "map-iw";

    group.forEach(function (item) {
      var block = document.createElement("div");
      block.className = "map-iw-item";

      var titleLink = document.createElement("a");
      titleLink.className = "map-iw-title";
      titleLink.href = item.url;
      titleLink.target = "_blank";
      titleLink.rel = "noopener noreferrer";
      var tags = [];
      if (item.isNew) tags.push("[NEW]");
      if (item.isPriority) tags.push("[優先]");
      if (item.isElevator) tags.push("[電梯]");
      titleLink.textContent = (tags.length ? tags.join("") + " " : "") + item.title;
      block.appendChild(titleLink);

      var priceEl = document.createElement("div");
      priceEl.className = "map-iw-price";
      var dropTxt = item.isDrop && item.prevPrice ? "（降價 原 $" + item.prevPrice.toLocaleString() + "）" : "";
      priceEl.textContent = "NT$ " + item.price.toLocaleString() + " / 月" + dropTxt;
      block.appendChild(priceEl);

      var meta = document.createElement("div");
      meta.className = "map-iw-meta";
      var commuteTxt = item.commuteMin !== null && item.commuteMin !== undefined
        ? "🚇 約 " + item.commuteMin + " 分鐘" + (item.commuteSummary ? "（" + item.commuteSummary + "）" : "")
        : "（未計算通勤時間）";
      var line1 = document.createElement("div");
      line1.textContent = commuteTxt;
      var line2 = document.createElement("div");
      line2.textContent = "📍 " + item.addr + " ｜ " + item.layout + " ｜ " + item.area + " ｜ " + item.floor;
      meta.appendChild(line1);
      meta.appendChild(line2);
      block.appendChild(meta);

      var gmapLink = document.createElement("a");
      gmapLink.className = "map-iw-gmap";
      gmapLink.href = "https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(coords.lat + "," + coords.lng);
      gmapLink.target = "_blank";
      gmapLink.rel = "noopener noreferrer";
      gmapLink.textContent = "在 Google 地圖開啟 ↗";
      block.appendChild(gmapLink);

      root.appendChild(block);
    });

    return root;
  }

  function clearActiveMarkers() {
    activeMarkers.forEach(function (m) { m.map = null; });
    activeMarkers = [];
    markersByListingId = {};
  }

  function fitMapToMarkers() {
    if (!mapInstance || !LatLngBoundsCtor) return;
    if (activeMarkers.length === 0) {
      if (mapData.destination) {
        mapInstance.setCenter({ lat: mapData.destination.lat, lng: mapData.destination.lng });
        mapInstance.setZoom(12);
      }
      return;
    }
    var bounds = new LatLngBoundsCtor();
    activeMarkers.forEach(function (m) {
      if (m.position) bounds.extend(m.position);
    });
    if (mapData.destination) {
      bounds.extend({ lat: mapData.destination.lat, lng: mapData.destination.lng });
    }
    mapInstance.fitBounds(bounds, 48);
  }

  function syncMapMarkers(shouldFit) {
    if (!mapInstance || !AdvancedMarkerCtor) return;
    clearActiveMarkers();
    if (infoWindow) infoWindow.close();

    var groups = {};
    var mappedCount = 0;
    var unmappedCount = 0;

    lastVisibleIds.forEach(function (id) {
      var item = mapData.listings[id];
      if (!item) return;
      if (typeof item.lat !== "number" || typeof item.lng !== "number" || !Number.isFinite(item.lat) || !Number.isFinite(item.lng)) {
        unmappedCount += 1;
        return;
      }
      mappedCount += 1;
      var key = item.lat.toFixed(5) + "," + item.lng.toFixed(5);
      if (!groups[key]) groups[key] = { lat: item.lat, lng: item.lng, items: [] };
      groups[key].items.push(item);
    });

    var groupKeys = Object.keys(groups);
    groupKeys.forEach(function (key) {
      var grp = groups[key];
      var pos = { lat: grp.lat, lng: grp.lng };
      var pinEl = buildPinElement(grp.items);
      var marker = new AdvancedMarkerCtor({
        map: mapInstance,
        position: pos,
        title: grp.items[0].title,
      });
      marker.append(pinEl);

      var entry = { marker: marker, group: grp.items, pos: pos };
      marker.addListener("click", function () {
        if (!infoWindow) return;
        infoWindow.setContent(buildInfoWindowDom(grp.items, pos));
        infoWindow.open({ map: mapInstance, anchor: marker, shouldFocus: false });
      });

      activeMarkers.push(marker);
      grp.items.forEach(function (it) { markersByListingId[it.id] = entry; });
    });

    if (mapStatusEl) {
      var msg = "地圖已標記 " + mappedCount + " / " + lastVisibleIds.length + " 筆篩選物件（共 " + groupKeys.length + " 個地點）";
      if (unmappedCount > 0) msg += " · 缺座標 " + unmappedCount + " 筆";
      mapStatusEl.textContent = msg;
    }

    if (shouldFit) fitMapToMarkers();
  }

  function focusListingOnMap(listingId) {
    var entry = markersByListingId[listingId];
    if (!entry || !mapInstance || !infoWindow) return false;
    mapInstance.panTo(entry.pos);
    if ((mapInstance.getZoom() || 0) < 16) mapInstance.setZoom(16);
    infoWindow.setContent(buildInfoWindowDom(entry.group, entry.pos));
    infoWindow.open({ map: mapInstance, anchor: entry.marker, shouldFocus: false });
    return true;
  }

  function bootstrapGoogleMaps(apiKey) {
    if (!mapBootstrapped) {
      mapBootstrapped = true;
      loadedKey = apiKey;
      (g=>{var h,a,k,p="The Google Maps JavaScript API",c="google",l="importLibrary",q="__ib__",m=document,b=window;b=b[c]||(b[c]={});var d=b.maps||(b.maps={}),r=new Set,e=new URLSearchParams,u=()=>h||(h=new Promise(async(f,n)=>{await (a=m.createElement("script"));e.set("libraries",[...r]+"");for(k in g)e.set(k.replace(/[A-Z]/g,t=>"_"+t[0].toLowerCase()),g[k]);e.set("callback",c+".maps."+q);a.src=`https://maps.${c}apis.com/maps/api/js?`+e;d[q]=f;a.onerror=()=>h=n(Error(p+" could not load."));a.nonce=m.querySelector("script[nonce]")?.nonce||"";m.head.append(a)}));d[l]?console.warn(p+" only loads once. Ignoring:",g):d[l]=(f,...n)=>r.add(f)&&u().then(()=>d[l](f,...n))})({
        key: apiKey,
        v: "weekly",
        language: "zh-TW",
        region: "TW",
      });
    }
  }

  window.gm_authFailure = function () {
    showMapError("Google Maps API Key 驗證失敗或未啟用 Maps JavaScript API，請確認 Key 後重新貼上。");
    if (mapKeyBox) mapKeyBox.classList.remove("hidden");
    if (mapToolbar) mapToolbar.classList.add("hidden");
    if (mapEl) mapEl.classList.add("hidden");
  };

  function ensureMapInitialized() {
    var apiKey = getEffectiveKey();
    if (!apiKey) {
      if (mapKeyBox) mapKeyBox.classList.remove("hidden");
      if (mapToolbar) mapToolbar.classList.add("hidden");
      if (mapEl) mapEl.classList.add("hidden");
      return Promise.resolve(false);
    }

    if (mapPromise) return mapPromise;

    hideMapError();
    if (mapKeyBox) mapKeyBox.classList.add("hidden");
    if (mapToolbar) mapToolbar.classList.remove("hidden");
    if (mapEl) mapEl.classList.remove("hidden");
    if (mapStatusEl) mapStatusEl.textContent = "載入 Google 地圖中...";

    bootstrapGoogleMaps(apiKey);
    mapPromise = Promise.all([
      google.maps.importLibrary("maps"),
      google.maps.importLibrary("marker"),
      google.maps.importLibrary("core"),
    ]).then(function (libs) {
      var mapsLib = libs[0];
      var markerLib = libs[1];
      var coreLib = libs[2];
      var MapCtor = mapsLib.Map;
      var InfoWindowCtor = mapsLib.InfoWindow;
      AdvancedMarkerCtor = markerLib.AdvancedMarkerElement;
      PinElementCtor = markerLib.PinElement;
      LatLngBoundsCtor = coreLib.LatLngBounds;

      var dest = mapData.destination || { name: "台北車站", lat: 25.0478, lng: 121.517 };
      mapInstance = new MapCtor(mapEl, {
        center: { lat: dest.lat, lng: dest.lng },
        zoom: 12,
        mapId: "DEMO_MAP_ID",
        gestureHandling: "cooperative",
        internalUsageAttributionIds: ["gmp_git_agentskills_v1"],
      });

      infoWindow = new InfoWindowCtor({ maxWidth: 320 });

      var destPin = new PinElementCtor({
        background: "#dc2626",
        borderColor: "#991b1b",
        glyphText: "目",
        glyphColor: "#ffffff",
      });
      var destMarker = new AdvancedMarkerCtor({
        map: mapInstance,
        position: { lat: dest.lat, lng: dest.lng },
        title: dest.name,
      });
      destMarker.append(destPin);
      destMarker.addListener("click", function () {
        var box = document.createElement("div");
        box.className = "map-iw";
        var strong = document.createElement("strong");
        strong.textContent = "目的地：" + dest.name;
        box.appendChild(strong);
        infoWindow.setContent(box);
        infoWindow.open({ map: mapInstance, anchor: destMarker, shouldFocus: false });
      });

      syncMapMarkers(!pendingLocateId);
      if (pendingLocateId) {
        var targetId = pendingLocateId;
        pendingLocateId = null;
        focusListingOnMap(targetId);
      }
      return true;
    }).catch(function (err) {
      showMapError("載入 Google Maps 失敗：" + (err && err.message ? err.message : String(err)));
      if (mapKeyBox) mapKeyBox.classList.remove("hidden");
      if (mapToolbar) mapToolbar.classList.add("hidden");
      if (mapEl) mapEl.classList.add("hidden");
      return false;
    });

    return mapPromise;
  }

  function parsePrice(val) {
    var trimmed = String(val || "").trim();
    if (!trimmed) return null;
    var num = Number(trimmed);
    return Number.isFinite(num) ? num : null;
  }

  function applyFilters() {
    var minP = parsePrice(minInput.value);
    var maxP = parsePrice(maxInput.value);
    var shown = 0;
    var visibleIds = [];

    cards.forEach(function (card) {
      var dist = card.dataset.district || "";
      var price = Number(card.dataset.price);
      var distMatch = selectedDistricts.size === 0 || selectedDistricts.has(dist);
      var minMatch = minP === null || price >= minP;
      var maxMatch = maxP === null || price <= maxP;
      var visible = distMatch && minMatch && maxMatch;
      card.classList.toggle("hidden", !visible);
      if (visible) {
        shown += 1;
        if (card.dataset.id) visibleIds.push(card.dataset.id);
      }
    });

    lastVisibleIds = visibleIds;

    sections.forEach(function (section) {
      var hasVisible = section.querySelector(".listing-card:not(.hidden)") !== null;
      section.classList.toggle("hidden", !hasVisible);
    });

    if (countEl) countEl.textContent = String(shown);
    if (emptyEl) emptyEl.classList.toggle("hidden", shown > 0);
    if (allBtn) allBtn.classList.toggle("active", selectedDistricts.size === 0);
    districtBtns.forEach(function (btn) {
      btn.classList.toggle("active", selectedDistricts.has(btn.dataset.district));
    });

    if (mapInstance) syncMapMarkers(true);
  }

  if (allBtn) {
    allBtn.addEventListener("click", function () {
      selectedDistricts.clear();
      applyFilters();
    });
  }

  districtBtns.forEach(function (btn) {
    btn.addEventListener("click", function () {
      var dist = btn.dataset.district;
      if (selectedDistricts.has(dist)) {
        selectedDistricts.delete(dist);
      } else {
        selectedDistricts.add(dist);
      }
      applyFilters();
    });
  });

  if (minInput) minInput.addEventListener("input", applyFilters);
  if (maxInput) maxInput.addEventListener("input", applyFilters);
  if (resetBtn) {
    resetBtn.addEventListener("click", function () {
      selectedDistricts.clear();
      if (minInput) minInput.value = "";
      if (maxInput) maxInput.value = "";
      applyFilters();
    });
  }

  if (toggleMapBtn && mapPanel) {
    toggleMapBtn.addEventListener("click", function () {
      var willOpen = mapPanel.classList.contains("hidden");
      mapPanel.classList.toggle("hidden", !willOpen);
      updateMapToggleText();
      if (willOpen) ensureMapInitialized();
    });
  }

  if (keySaveBtn && keyInput) {
    keySaveBtn.addEventListener("click", function () {
      var val = String(keyInput.value || "").trim();
      if (!val) {
        showMapError("請先貼上有效的 Google Maps Demo Key 或 Maps JavaScript API Key。");
        return;
      }
      setStoredKey(val);
      if (mapBootstrapped && loadedKey !== val) {
        window.location.reload();
        return;
      }
      ensureMapInitialized();
    });
  }

  if (keyClearBtn) {
    keyClearBtn.addEventListener("click", function () {
      setStoredKey("");
      if (keyInput) keyInput.value = "";
      if (mapBootstrapped) {
        window.location.reload();
        return;
      }
      hideMapError();
    });
  }

  if (mapChangeKeyBtn && mapKeyBox) {
    mapChangeKeyBtn.addEventListener("click", function () {
      if (keyInput) keyInput.value = getStoredKey();
      mapKeyBox.classList.remove("hidden");
    });
  }

  if (mapFitBtn) {
    mapFitBtn.addEventListener("click", fitMapToMarkers);
  }

  document.addEventListener("click", function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest(".card-map-btn") : null;
    if (!btn || !mapPanel) return;
    var locateId = btn.dataset.locateId;
    if (!locateId) return;
    mapPanel.classList.remove("hidden");
    updateMapToggleText();
    mapPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    if (mapInstance) {
      focusListingOnMap(locateId);
    } else {
      pendingLocateId = locateId;
      ensureMapInitialized();
    }
  });

  applyFilters();
})();
</script>"""


def _is_priority_listing(item: EvaluatedListing, priority_districts: list[str]) -> bool:
    if not priority_districts:
        return False
    district_norm = _normalize_district(item.listing.district)
    full_addr = item.listing.full_address
    for raw in priority_districts:
        target = _normalize_district(raw)
        if not target:
            continue
        if district_norm:
            if district_norm == target:
                return True
        elif raw.strip() in full_addr or f"{target}區" in full_addr:
            return True
    return False


def _sort_matches(
    matches: list[EvaluatedListing],
    priority_districts: list[str] | None = None,
    prefer_elevator: bool = True,
    min_elevator_floors: int = 6,
) -> list[EvaluatedListing]:
    priorities = priority_districts or []
    return sorted(
        matches,
        key=lambda item: (
            0 if _is_priority_listing(item, priorities) else 1,
            0 if (prefer_elevator and is_elevator_building(item.listing, min_elevator_floors)) else 1,
            item.commute.duration_minutes if item.commute is not None else 9999,
            item.listing.price,
        ),
    )


class GmailNotifier:
    """Sends HTML + plain-text rental digest and error alerts via Gmail SMTP."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def _require_credentials(self) -> tuple[str, str, str]:
        sender = self.config.secrets.gmail_address
        app_password = self.config.secrets.gmail_app_password
        recipient = self.config.secrets.notify_email_to or sender
        if not sender or not app_password or not recipient:
            raise RuntimeError(
                "Gmail SMTP credentials missing (GMAIL_ADDRESS / GMAIL_APP_PASSWORD / NOTIFY_EMAIL_TO)"
            )
        return sender, app_password, recipient

    def _format_layout_label(self) -> str:
        has_suite = any(k in (2, 3) for k in self.config.search.effective_kinds)
        if self.config.search.layout == 1 and has_suite:
            return "1 房／套房（排除雅房）"
        return f"{self.config.search.layout} 房"

    def _format_price_label(self) -> str:
        low = self.config.search.min_price
        high = self.config.search.max_price
        if low <= 0:
            return f"NT$ {high:,} 以下"
        return f"NT$ {low:,}–{high:,}"

    def _report_tag(self) -> str:
        name = self.config.notification.report_name.strip()
        return f"[{name}]" if name else ""

    def render_report_text(self, matches: list[EvaluatedListing], stats: RunStats) -> str:
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
        dest = self.config.commute.destination_name
        priorities = self.config.notification.priority_districts
        prefer_elevator = self.config.notification.prefer_elevator
        min_floors = self.config.notification.min_elevator_floors
        ordered = _sort_matches(
            matches,
            priorities,
            prefer_elevator=prefer_elevator,
            min_elevator_floors=min_floors,
        )
        quota_note = " · 已達今日 API 上限，其餘物件將於明日續查" if stats.quota_reached else ""
        priority_note = f"｜優先顯示：{'、'.join(priorities)}" if priorities else ""
        elevator_note = "｜電梯大廈優先" if prefer_elevator else ""
        report_tag = f" {self._report_tag()}" if self._report_tag() else ""
        lines = [
            f"591 租屋每日快報{report_tag} ({today_str})",
            f"條件：{self._format_layout_label()}、{self._format_price_label()}、排除頂加、平日07:00大眾運輸至{dest} <= {self.config.commute.max_minutes}分鐘{priority_note}{elevator_note}",
            f"本次掃描：{stats.scraped_count} 筆｜符合通知：{len(ordered)} 筆{quota_note}",
            "",
        ]
        if not ordered:
            lines.append("今日沒有新的符合條件物件。")
            return "\n".join(lines)

        priority_matches = [m for m in ordered if _is_priority_listing(m, priorities)]
        other_matches = [m for m in ordered if not _is_priority_listing(m, priorities)]

        def _append_group(title: str | None, group: list[EvaluatedListing], start_idx: int) -> int:
            if not group:
                return start_idx
            if title:
                lines.append(title)
            idx = start_idx
            for item in group:
                lst = item.listing
                new_tag = "[NEW] " if item.is_new else ""
                prio_tag = "[優先地區] " if _is_priority_listing(item, priorities) else ""
                elev_tag = (
                    "[電梯大廈] "
                    if is_elevator_building(lst, min_floors=min_floors)
                    else ""
                )
                drop_note = (
                    f" [降價：原 ${item.previous_price:,}]"
                    if item.is_price_drop and item.previous_price is not None
                    else ""
                )
                commute_note = (
                    f"{item.commute.duration_minutes} 分鐘 ({item.commute.summary})"
                    if item.commute is not None
                    else "未計算通勤時間"
                )
                area_text = f"{lst.area_ping:g}坪" if lst.area_ping is not None else "坪數未知"
                lines.extend(
                    [
                        f"{idx}. {new_tag}{prio_tag}{elev_tag}{lst.title}{drop_note}",
                        f"   租金：NT$ {lst.price:,}/月｜通勤：{commute_note}",
                        f"   地點：{lst.full_address}｜{lst.layout or '2房'}｜{area_text}｜{lst.floor or '-'}",
                        f"   連結：{lst.url}",
                        "",
                    ]
                )
                idx += 1
            return idx

        if priority_matches:
            next_idx = _append_group(f"【優先關注地區（{'、'.join(priorities)}）】", priority_matches, 1)
            _append_group("【其他地區物件】", other_matches, next_idx)
        else:
            if priorities:
                lines.extend([f"（今日無{'、'.join(priorities)}新增物件）", ""])
            _append_group(None, other_matches, 1)
        return "\n".join(lines)

    def _render_card_html(
        self,
        item: EvaluatedListing,
        dest: str,
        is_priority: bool,
        is_elevator: bool,
        show_map_btn: bool = False,
        compact_classes: bool = False,
    ) -> str:
        lst = item.listing
        title = html.escape(lst.title)
        url = html.escape(lst.url)
        addr = html.escape(lst.full_address or "-")
        layout = html.escape(lst.layout or "2房")
        floor = html.escape(lst.floor or "-")
        area = f"{lst.area_ping:g} 坪" if lst.area_ping is not None else "坪數未知"
        id_attr = html.escape(lst.external_id, quote=True)
        district_attr = html.escape(_district_label(lst), quote=True)
        map_btn_html = (
            f'<button type="button" class="card-map-btn" data-locate-id="{id_attr}">📍 地圖定位</button>'
            if show_map_btn and lst.lat is not None and lst.lng is not None
            else ""
        )

        if compact_classes:
            new_badge = '<span class="b-n">NEW</span>' if item.is_new else ""
            prio_badge = '<span class="b-p">優先地區</span>' if is_priority else ""
            elevator_badge = '<span class="b-e">🏢 電梯大廈</span>' if is_elevator else ""
            badge_html = (
                f'<span class="b-d">降價（原 ${item.previous_price:,}）</span>'
                if item.is_price_drop and item.previous_price is not None
                else ""
            )
            if item.commute is not None:
                commute_html = (
                    f'<div class="lc-c">🚇 約 {item.commute.duration_minutes} 分鐘到{dest}'
                    f'<div class="lc-cs">{html.escape(item.commute.summary)}</div></div>'
                )
            else:
                commute_html = '<div class="lc-ce">（本次跳過通勤時間試算）</div>'
            tags_html = "".join(
                f'<span class="lc-tag">{html.escape(tag)}</span>' for tag in lst.tags[:6]
            )
            card_cls = "listing-card lc lc-p" if is_priority else "listing-card lc"
            return (
                f'<div class="{card_cls}" data-id="{id_attr}" data-district="{district_attr}" data-price="{lst.price}">'
                f'<div class="lc-hd">{new_badge}{prio_badge}{elevator_badge}<a href="{url}" class="lc-link">{title}</a>{badge_html}</div>'
                f'<div class="lc-price">NT$ {lst.price:,} <span class="lc-unit">/ 月</span></div>'
                f"{commute_html}"
                f'<div class="lc-addr">📍 {addr} ｜ {layout} ｜ {area} ｜ {floor}{map_btn_html}</div>'
                f'<div class="lc-tags">{tags_html}</div>'
                f"</div>"
            )

        new_badge = ""
        if item.is_new:
            new_badge = (
                '<span style="display:inline-block;background:#dc2626;color:#ffffff;'
                'font-size:11px;font-weight:700;padding:2px 7px;border-radius:999px;'
                'margin-right:6px;letter-spacing:0.5px;">NEW</span>'
            )

        prio_badge = ""
        border_style = "border:1px solid #e2e8f0;"
        if is_priority:
            border_style = "border:2px solid #f59e0b;"
            prio_badge = (
                '<span style="display:inline-block;background:#fef3c7;color:#92400e;'
                'font-size:12px;font-weight:700;padding:2px 8px;border-radius:999px;'
                'margin-right:6px;">優先地區</span>'
            )

        elevator_badge = ""
        if is_elevator:
            elevator_badge = (
                '<span style="display:inline-block;background:#dbeafe;color:#1e40af;'
                'font-size:12px;font-weight:700;padding:2px 8px;border-radius:999px;'
                'margin-right:6px;">🏢 電梯大廈</span>'
            )

        badge_html = ""
        if item.is_price_drop and item.previous_price is not None:
            badge_html = (
                f'<span style="display:inline-block;background:#dcfce7;color:#166534;'
                f'font-size:12px;font-weight:700;padding:2px 8px;border-radius:999px;'
                f'margin-left:8px;">降價（原 ${item.previous_price:,}）</span>'
            )

        if item.commute is not None:
            commute_html = (
                f'<div style="color:#0f766e;font-weight:600;margin:6px 0;">'
                f'🚇 約 {item.commute.duration_minutes} 分鐘到{dest}'
                f'<div style="color:#475569;font-weight:400;font-size:13px;margin-top:2px;">'
                f'{html.escape(item.commute.summary)}</div></div>'
            )
        else:
            commute_html = (
                '<div style="color:#64748b;font-size:13px;margin:6px 0;">'
                '（本次跳過通勤時間試算）</div>'
            )

        tags_html = "".join(
            f'<span style="display:inline-block;background:#f1f5f9;color:#475569;'
            f'font-size:12px;padding:2px 7px;border-radius:4px;margin-right:4px;margin-top:4px;">'
            f'{html.escape(tag)}</span>'
            for tag in lst.tags[:6]
        )

        return f"""
                <div class="listing-card" data-id="{id_attr}" data-district="{district_attr}" data-price="{lst.price}" style="{border_style}border-radius:10px;padding:16px;margin-bottom:14px;background:#ffffff;">
                  <div style="font-size:16px;font-weight:700;line-height:1.4;">
                    {new_badge}{prio_badge}{elevator_badge}<a href="{url}" style="color:#1d4ed8;text-decoration:none;">{title}</a>{badge_html}
                  </div>
                  <div style="font-size:18px;font-weight:700;color:#dc2626;margin-top:6px;">
                    NT$ {lst.price:,} <span style="font-size:13px;font-weight:400;color:#64748b;">/ 月</span>
                  </div>
                  {commute_html}
                  <div style="color:#334155;font-size:14px;margin-top:4px;">
                    📍 {addr} ｜ {layout} ｜ {area} ｜ {floor}{map_btn_html}
                  </div>
                  <div style="margin-top:6px;">{tags_html}</div>
                </div>
                """

    def _render_filter_bar_html(
        self, ordered: list[EvaluatedListing], priorities: list[str]
    ) -> str:
        total = len(ordered)
        counts = Counter(_district_label(item.listing) for item in ordered)
        prio_norms = {_normalize_district(p) for p in priorities if _normalize_district(p)}
        sorted_districts = sorted(
            counts.items(),
            key=lambda kv: (0 if _normalize_district(kv[0]) in prio_norms else 1, -kv[1], kv[0]),
        )
        chips = [
            f'<button type="button" id="filter-district-all" class="district-chip active" data-district="">全部區域 ({total})</button>'
        ]
        for dist_name, cnt in sorted_districts:
            escaped = html.escape(dist_name, quote=True)
            chips.append(
                f'<button type="button" class="district-chip" data-district="{escaped}">{escaped} ({cnt})</button>'
            )

        min_p = min(item.listing.price for item in ordered)
        max_p = max(item.listing.price for item in ordered)
        return (
            '<div id="filter-bar" class="filter-bar">'
            '<div class="filter-row">'
            '<span class="filter-label">區域（可複選）</span>'
            f'<div class="district-chips">{"".join(chips)}</div>'
            "</div>"
            '<div class="filter-row">'
            '<span class="filter-label">月租金（NT$）</span>'
            f'<input id="filter-min-price" class="price-input" type="number" min="0" step="500" inputmode="numeric" placeholder="最低 (如 {min_p})">'
            "<span>～</span>"
            f'<input id="filter-max-price" class="price-input" type="number" min="0" step="500" inputmode="numeric" placeholder="最高 (如 {max_p})">'
            '<button type="button" id="filter-reset" class="reset-btn">重設篩選</button>'
            '<button type="button" id="toggle-map-btn" class="map-toggle-btn">🗺️ 在 Google 地圖顯示篩選物件</button>'
            f'<span id="filter-status" class="filter-status">顯示 <strong id="filter-count">{total}</strong> / {total} 筆</span>'
            "</div>"
            "</div>"
        )

    def _render_map_panel_html(self) -> str:
        return (
            '<div id="map-panel" class="map-panel hidden">'
            '<div id="map-key-box" class="map-key-box hidden">'
            "<div>請貼上免費 <strong>Google Maps Demo Key</strong>（或您的 Maps JavaScript API Key，僅儲存在此瀏覽器 localStorage）："
            '<a href="https://mapsplatform.google.com/maps-demo-key?utm_campaign=gmp_git_agentskills_v1" '
            'target="_blank" rel="noopener noreferrer" style="color:#1d4ed8;margin-left:6px;">取得免費 Maps Demo Key ↗</a></div>'
            '<div class="map-key-row">'
            '<input id="gmaps-key-input" type="password" class="key-input" placeholder="貼上免費 Maps Demo Key 或 Maps JS API Key">'
            '<button type="button" id="gmaps-key-save" class="map-toggle-btn">儲存並載入地圖</button>'
            '<button type="button" id="gmaps-key-clear" class="reset-btn">清除已存 Key</button>'
            "</div>"
            "</div>"
            '<div id="map-error" class="map-error hidden"></div>'
            '<div id="map-toolbar" class="map-toolbar hidden">'
            '<span id="map-status" class="map-status"></span>'
            '<button type="button" id="map-fit-btn" class="reset-btn">縮放至全部結果</button>'
            '<button type="button" id="map-change-key-btn" class="reset-btn">更換 Key</button>'
            "</div>"
            '<div id="report-map" class="report-map hidden"></div>'
            "</div>"
        )

    def _build_map_payload_json(
        self,
        ordered: list[EvaluatedListing],
        priorities: list[str],
        min_floors: int,
        embed_map_key: str,
    ) -> str:
        listings_payload: dict[str, dict[str, object]] = {}
        for item in ordered:
            lst = item.listing
            listings_payload[lst.external_id] = {
                "id": lst.external_id,
                "title": lst.title,
                "price": lst.price,
                "district": _district_label(lst),
                "addr": lst.full_address or "-",
                "layout": lst.layout or "2房",
                "area": f"{lst.area_ping:g} 坪" if lst.area_ping is not None else "坪數未知",
                "floor": lst.floor or "-",
                "url": lst.url,
                "commuteMin": item.commute.duration_minutes if item.commute is not None else None,
                "commuteSummary": item.commute.summary if item.commute is not None else "",
                "isPriority": _is_priority_listing(item, priorities),
                "isElevator": is_elevator_building(lst, min_floors=min_floors),
                "isNew": item.is_new,
                "isDrop": item.is_price_drop,
                "prevPrice": item.previous_price,
                "lat": lst.lat,
                "lng": lst.lng,
            }
        payload = {
            "destination": {
                "name": self.config.commute.destination_name,
                "lat": self.config.commute.destination_lat,
                "lng": self.config.commute.destination_lng,
            },
            "embedKey": embed_map_key.strip(),
            "listings": listings_payload,
        }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace(
            "</", "<\\/"
        )

    def render_report_html(
        self,
        matches: list[EvaluatedListing],
        stats: RunStats,
        embed_map_key: str = "",
    ) -> str:
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
        dest = html.escape(self.config.commute.destination_name)
        priorities = self.config.notification.priority_districts
        prefer_elevator = self.config.notification.prefer_elevator
        min_floors = self.config.notification.min_elevator_floors
        ordered = _sort_matches(
            matches,
            priorities,
            prefer_elevator=prefer_elevator,
            min_elevator_floors=min_floors,
        )

        priority_matches = [m for m in ordered if _is_priority_listing(m, priorities)]
        other_matches = [m for m in ordered if not _is_priority_listing(m, priorities)]

        sections: list[str] = []
        if priority_matches:
            prio_label = html.escape("、".join(priorities))
            prio_parts = [
                f'<h3 style="margin:14px 0 10px;font-size:16px;color:#92400e;">⭐ 優先關注地區（{prio_label}）</h3>'
            ]
            prio_parts.extend(
                self._render_card_html(
                    item,
                    dest,
                    is_priority=True,
                    is_elevator=is_elevator_building(item.listing, min_floors=min_floors),
                    show_map_btn=True,
                    compact_classes=True,
                )
                for item in priority_matches
            )
            sections.append('<div class="report-section">\n' + "\n".join(prio_parts) + "\n</div>")
            if other_matches:
                other_parts = [
                    '<h3 style="margin:20px 0 10px;font-size:16px;color:#1e293b;">📋 其他符合條件物件</h3>'
                ]
                other_parts.extend(
                    self._render_card_html(
                        item,
                        dest,
                        is_priority=False,
                        is_elevator=is_elevator_building(item.listing, min_floors=min_floors),
                        show_map_btn=True,
                        compact_classes=True,
                    )
                    for item in other_matches
                )
                sections.append(
                    '<div class="report-section">\n' + "\n".join(other_parts) + "\n</div>"
                )
        elif other_matches:
            other_parts: list[str] = []
            if priorities:
                prio_label = html.escape("、".join(priorities))
                other_parts.append(
                    f'<p style="color:#64748b;font-size:13px;margin:0 0 12px;">（今日無{prio_label}新增物件）</p>'
                )
            other_parts.extend(
                self._render_card_html(
                    item,
                    dest,
                    is_priority=False,
                    is_elevator=is_elevator_building(item.listing, min_floors=min_floors),
                    show_map_btn=True,
                    compact_classes=True,
                )
                for item in other_matches
            )
            sections.append('<div class="report-section">\n' + "\n".join(other_parts) + "\n</div>")

        body_inner = (
            "\n".join(sections)
            if sections
            else '<p style="color:#475569;">今日沒有新的符合條件物件。</p>'
        )

        head_extra = f'\n<meta name="viewport" content="width=device-width, initial-scale=1">\n{_REPORT_FILTER_STYLE}' if ordered else ""
        filter_bar_html = self._render_filter_bar_html(ordered, priorities) if ordered else ""
        map_panel_html = self._render_map_panel_html() if ordered else ""
        filter_empty_html = (
            '<p id="filter-empty" class="hidden" style="color:#475569;text-align:center;padding:24px 0;">沒有符合目前篩選條件的物件。</p>'
            if ordered
            else ""
        )
        map_data_script_html = (
            f'<script id="report-map-data" type="application/json">{self._build_map_payload_json(ordered, priorities, min_floors, embed_map_key)}</script>'
            if ordered
            else ""
        )
        filter_script_html = _REPORT_FILTER_SCRIPT if ordered else ""

        priority_header_note = (
            f" ｜ 優先顯示：{html.escape('、'.join(priorities))}" if priorities else ""
        )
        elevator_header_note = " ｜ 電梯大廈優先" if prefer_elevator else ""
        report_tag_html = f" {html.escape(self._report_tag())}" if self._report_tag() else ""

        return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head><meta charset="utf-8">{head_extra}</head>
<body style="font-family:'Microsoft JhengHei',Arial,sans-serif;background:#f8fafc;color:#0f172a;padding:20px;margin:0;">
  <div style="max-width:680px;margin:0 auto;">
    <div style="background:#0f172a;color:#ffffff;padding:18px 20px;border-radius:10px;margin-bottom:16px;">
      <h2 style="margin:0;font-size:20px;">591 租屋每日精選通知{report_tag_html}（{today_str}）</h2>
      <p style="margin:6px 0 0;font-size:13px;color:#cbd5e1;">
        {html.escape(self._format_layout_label())} ｜ {html.escape(self._format_price_label())} ｜ 排除頂加 ｜ 平日 07:00 大眾運輸至{dest} ≤ {self.config.commute.max_minutes} 分鐘{priority_header_note}{elevator_header_note}
      </p>
      <p style="margin:6px 0 0;font-size:12px;color:#94a3b8;">
        目前有效 {len(ordered)} 筆（今日新增 {stats.new_count} · 下架移除 {stats.removed_count}） · 本次掃描 {stats.scraped_count} 筆 · Commute API 呼叫 {stats.api_calls} 次（快取命中 {stats.commute_cache_hits} 次）{" · 已達今日 API 上限，其餘物件將於明日續查" if stats.quota_reached else ""}
      </p>
    </div>
    {filter_bar_html}
    {map_panel_html}
    {body_inner}
    {filter_empty_html}
  </div>
  {map_data_script_html}
  {filter_script_html}
</body>
</html>"""

    def _select_inline_preview(
        self, ordered: list[EvaluatedListing]
    ) -> tuple[list[EvaluatedListing], str]:
        limit = max(0, self.config.notification.inline_preview_limit)
        highlights = [m for m in ordered if m.is_new or m.is_price_drop]
        if highlights:
            preview = highlights[:limit]
            heading = f"🔥 今日新增／降價重點搶先看（顯示 {len(preview)} / {len(highlights)} 筆）"
        else:
            preview = ordered[:limit]
            heading = f"⭐ 目前精選前 {len(preview)} 筆（共 {len(ordered)} 筆有效物件）"
        return preview, heading

    def render_email_summary_text(
        self, all_matches: list[EvaluatedListing], stats: RunStats
    ) -> str:
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
        dest = self.config.commute.destination_name
        priorities = self.config.notification.priority_districts
        prefer_elevator = self.config.notification.prefer_elevator
        min_floors = self.config.notification.min_elevator_floors
        ordered = _sort_matches(
            all_matches,
            priorities,
            prefer_elevator=prefer_elevator,
            min_elevator_floors=min_floors,
        )
        new_cnt = stats.new_count or sum(1 for m in ordered if m.is_new)
        drop_cnt = sum(1 for m in ordered if m.is_price_drop)
        prio_cnt = sum(1 for m in ordered if _is_priority_listing(m, priorities))
        elev_cnt = sum(
            1 for m in ordered if is_elevator_building(m.listing, min_floors=min_floors)
        )
        quota_note = " · 已達今日 API 上限，其餘物件將於明日續查" if stats.quota_reached else ""
        report_tag = f" {self._report_tag()}" if self._report_tag() else ""

        lines = [
            f"591 租屋每日摘要{report_tag} ({today_str})",
            f"條件：{self._format_layout_label()}、{self._format_price_label()}、排除頂加、平日07:00大眾運輸至{dest} <= {self.config.commute.max_minutes}分鐘",
            f"目前有效：{len(ordered)} 筆（今日新增 {new_cnt}｜降價 {drop_cnt}｜下架移除 {stats.removed_count}｜優先地區 {prio_cnt}｜電梯大廈 {elev_cnt}）{quota_note}",
            f"📎 完整清單（共 {len(ordered)} 筆）已夾帶於附件 HTML 檔案中，請點開附件瀏覽完整清單。",
            "",
        ]
        if not ordered:
            lines.append("目前沒有符合條件的有效物件。")
            return "\n".join(lines)

        preview, heading = self._select_inline_preview(ordered)
        if preview:
            lines.append(heading)
            for idx, item in enumerate(preview, start=1):
                lst = item.listing
                new_tag = "[NEW] " if item.is_new else ""
                prio_tag = "[優先地區] " if _is_priority_listing(item, priorities) else ""
                elev_tag = (
                    "[電梯大廈] "
                    if is_elevator_building(lst, min_floors=min_floors)
                    else ""
                )
                drop_note = (
                    f" [降價：原 ${item.previous_price:,}]"
                    if item.is_price_drop and item.previous_price is not None
                    else ""
                )
                commute_note = (
                    f"{item.commute.duration_minutes} 分鐘 ({item.commute.summary})"
                    if item.commute is not None
                    else "未計算通勤時間"
                )
                lines.extend(
                    [
                        f"{idx}. {new_tag}{prio_tag}{elev_tag}{lst.title}{drop_note}",
                        f"   租金：NT$ {lst.price:,}/月｜通勤：{commute_note}｜{lst.full_address}",
                        f"   連結：{lst.url}",
                    ]
                )
            lines.append("")

        remaining = len(ordered) - len(preview)
        if remaining > 0:
            lines.append(f"其餘 {remaining} 筆請見附件完整 HTML 報表。")
        return "\n".join(lines)

    def render_email_summary_html(
        self, all_matches: list[EvaluatedListing], stats: RunStats
    ) -> str:
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
        dest = html.escape(self.config.commute.destination_name)
        priorities = self.config.notification.priority_districts
        prefer_elevator = self.config.notification.prefer_elevator
        min_floors = self.config.notification.min_elevator_floors
        ordered = _sort_matches(
            all_matches,
            priorities,
            prefer_elevator=prefer_elevator,
            min_elevator_floors=min_floors,
        )
        new_cnt = stats.new_count or sum(1 for m in ordered if m.is_new)
        drop_cnt = sum(1 for m in ordered if m.is_price_drop)
        prio_cnt = sum(1 for m in ordered if _is_priority_listing(m, priorities))
        elev_cnt = sum(
            1 for m in ordered if is_elevator_building(m.listing, min_floors=min_floors)
        )
        report_tag_html = f" {html.escape(self._report_tag())}" if self._report_tag() else ""

        preview, heading = self._select_inline_preview(ordered)
        cards_html = [
            self._render_card_html(
                item,
                dest,
                is_priority=_is_priority_listing(item, priorities),
                is_elevator=is_elevator_building(item.listing, min_floors=min_floors),
            )
            for item in preview
        ]
        remaining = len(ordered) - len(preview)
        footer_note = (
            f'<p style="color:#475569;font-size:13px;margin-top:12px;">其餘 <strong>{remaining}</strong> 筆請見附件完整 HTML 報表。</p>'
            if remaining > 0
            else ""
        )
        preview_block = (
            f'<h3 style="margin:14px 0 10px;font-size:16px;color:#1e293b;">{html.escape(heading)}</h3>'
            + "\n".join(cards_html)
            + footer_note
            if preview
            else '<p style="color:#475569;">目前沒有符合條件的有效物件。</p>'
        )

        return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head><meta charset="utf-8"></head>
<body style="font-family:'Microsoft JhengHei',Arial,sans-serif;background:#f8fafc;color:#0f172a;padding:20px;margin:0;">
  <div style="max-width:680px;margin:0 auto;">
    <div style="background:#0f172a;color:#ffffff;padding:18px 20px;border-radius:10px;margin-bottom:14px;">
      <h2 style="margin:0;font-size:20px;">591 租屋每日摘要{report_tag_html}（{today_str}）</h2>
      <p style="margin:6px 0 0;font-size:13px;color:#cbd5e1;">
        {html.escape(self._format_layout_label())} ｜ {html.escape(self._format_price_label())} ｜ 平日 07:00 至{dest} ≤ {self.config.commute.max_minutes} 分鐘
      </p>
      <p style="margin:6px 0 0;font-size:12px;color:#94a3b8;">
        有效 {len(ordered)} 筆 · 今日新增 {new_cnt} · 降價 {drop_cnt} · 下架移除 {stats.removed_count} · 優先地區 {prio_cnt} · 電梯 {elev_cnt} · API {stats.api_calls} 次（快取 {stats.commute_cache_hits}）{" · 已達今日 API 上限" if stats.quota_reached else ""}
      </p>
    </div>
    <div style="background:#eff6ff;border:1px solid #bfdbfe;color:#1e40af;padding:12px 14px;border-radius:8px;font-size:14px;margin-bottom:16px;">
      📎 完整清單（共 <strong>{len(ordered)}</strong> 筆目前有效物件）已夾帶於附件 HTML 檔案中，請點開附件瀏覽完整清單（不截斷）。
    </div>
    {preview_block}
  </div>
</body>
</html>"""

    def _send_email(
        self,
        subject: str,
        text_body: str,
        html_body: str | None = None,
        attachments: list[tuple[str, str | bytes, str, str]] | None = None,
    ) -> None:
        sender, app_password, recipient = self._require_credentials()
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = recipient
        msg.set_content(text_body, subtype="plain", charset="utf-8")
        if html_body:
            msg.add_alternative(html_body, subtype="html", charset="utf-8")
        for filename, data, maintype, subtype in attachments or []:
            if isinstance(data, str) and maintype == "text":
                msg.add_attachment(
                    data, subtype=subtype, charset="utf-8", filename=filename
                )
            else:
                msg.add_attachment(
                    data, maintype=maintype, subtype=subtype, filename=filename
                )

        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=180) as smtp:
                    smtp.login(sender, app_password)
                    smtp.send_message(msg)
                return
            except (smtplib.SMTPServerDisconnected, TimeoutError, OSError) as exc:
                # smtplib.SMTPException subclasses OSError; retry only disconnects/socket timeouts.
                if (
                    isinstance(exc, smtplib.SMTPException)
                    and not isinstance(exc, smtplib.SMTPServerDisconnected)
                ) or attempt >= max_attempts:
                    raise
                wait_sec = 3 * attempt
                logger.warning(
                    "Gmail SMTP send failed (attempt %d/%d): %s; retrying in %ds.",
                    attempt,
                    max_attempts,
                    exc,
                    wait_sec,
                )
                time.sleep(wait_sec)

    def send_daily_report(self, matches: list[EvaluatedListing], stats: RunStats) -> bool:
        """Send summary Gmail with complete active HTML attached. Returns True if sent."""
        if not matches and not self.config.notification.send_when_empty:
            return False
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
        tag = self._report_tag()
        new_cnt = stats.new_count or sum(1 for m in matches if m.is_new)
        if matches:
            subject = (
                f"[591租屋通知]{tag} 共 {len(matches)} 間有效物件"
                f"（新增 {new_cnt}｜下架移除 {stats.removed_count}）（{today_str}）"
            )
        else:
            subject = f"[591租屋通知]{tag} 目前無符合條件物件（{today_str}）"

        raw_name = self.config.notification.report_name.strip() or "租屋清單"
        safe_name = re.sub(r'[\\/:*?"<>|\s]+', "_", raw_name)
        attachment_name = f"591_{safe_name}_{today_str}.html"
        full_html = self.render_report_html(matches, stats)

        text_body = self.render_email_summary_text(matches, stats)
        html_body = self.render_email_summary_html(matches, stats)
        self._send_email(
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            attachments=[(attachment_name, full_html, "text", "html")],
        )
        return True

    def send_error_alert(self, error_message: str) -> None:
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M")
        subject = f"[591租屋通知][異常告警] 每日排程執行失敗（{today_str}）"
        text_body = (
            "591 租屋自動搜尋工具在執行時發生錯誤，請檢查電腦排程或網站結構是否變更。\n\n"
            f"錯誤訊息：\n{error_message}\n"
        )
        self._send_email(subject=subject, text_body=text_body)

    def send_test_email(self) -> None:
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M")
        self._send_email(
            subject=f"[591租屋通知] Gmail 通知設定測試成功（{today_str}）",
            text_body="如果您收到這封信，代表 Gmail SMTP 應用程式密碼設定正常，可以接收每日租屋通知！",
        )
