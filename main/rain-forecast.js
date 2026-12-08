export function setupRainForecast(map, onVisibilityChange) {
  const mode = document.getElementById("viewMode");
  const panel = document.getElementById("rainForecast");
  const status = document.getElementById("rainStatus");
  const time = document.getElementById("rainTime");
  const productSelect = document.getElementById("rainProduct");
  const provenance = document.getElementById("rainMembers");
  const play = document.getElementById("rainPlay");
  const reload = document.getElementById("rainReload");
  const opacity = document.getElementById("rainOpacity");
  const manifestUrl = new URL("./nowcast/manifest.json", import.meta.url);
  let manifest;
  let layer;
  let timer;
  let requestId = 0;
  let loading = false;
  let active = false;
  let mapLabel;
  let refreshing = false;
  let refreshError = "";

  function currentProduct() {
    return manifest.products.find((item) => item.id === productSelect.value);
  }

  const legend = L.control({ position: "bottomleft" });
  legend.onAdd = () => {
    const div = L.DomUtil.create("div", "rain-map-legend");
    L.DomEvent.disableClickPropagation(div);
    L.DomEvent.disableScrollPropagation(div);
    mapLabel = document.createElement("div");
    div.append(mapLabel);
    const title = document.createElement("strong");
    const product = currentProduct();
    title.textContent = `${product.label} (${product.units})`;
    div.append(title);
    const scale = document.createElement("div");
    scale.className = "rain-scale";
    for (let i = 0; i < product.levels.length; i += 1) {
      const bin = document.createElement("span");
      bin.style.backgroundColor = product.colors[i];
      bin.textContent = `${product.levels[i]}${i === product.levels.length - 1 ? "+" : ""}`;
      scale.append(bin);
    }
    div.append(scale);
    return div;
  };

  function stop() {
    clearTimeout(timer);
    timer = undefined;
    play.textContent = "Play forecast";
  }

  function controls() {
    productSelect.disabled = loading || !manifest;
    time.disabled = loading || !manifest;
    play.disabled = loading || !manifest;
    reload.disabled = loading;
  }

  function describe(frame) {
    const age = Math.abs(Date.now() - Date.parse(manifest.analysisTime));
    const product = currentProduct();
    if (manifest.radar) {
      const stale = age > manifest.radar.freshnessLimitMinutes * 60000;
      if (product.source.startsWith("terrain")) {
        const source = product.source === "terrain-uplift"
          ? "WRF/DEM kinematic uplift proxy, not observed vertical motion or rainfall."
          : product.source === "terrain-factor"
          ? "Relative adjustment to radar-only advection, not a probability. Dry radar pixels remain dry."
          : product.source === "terrain-spread"
          ? "Terrain-member sensitivity, not calibrated uncertainty. Zero at the initial frame by construction."
          : frame.leadMinutes === 0
          ? "Initial radar estimate, unchanged by terrain."
          : "Experimental terrain-adjusted radar prediction; no WRF precipitation blended in.";
        return `${source} ${stale ? "STALE RADAR / REGENERATE. " : ""}` +
          `Radar input: ${manifest.analysisTime} (${Math.floor(age / 60000)} min old). ` +
          `Valid: ${frame.validTime} (+${frame.leadMinutes} min). ${product.label}: ${product.description}. ` +
          "Radar motion is unchanged; terrain forcing uses earth-relative 10 m / 100 m winds, 2 m humidity and temperature, " +
          "cloud cover, sea-level pressure and CAPE. Adjustment limited to 0.5x-2x radar-only rain. " +
          "Surface fields do not resolve cloud-layer winds or stability. Uncalibrated; forecast skill not yet validated.";
      }
      const source = product.source === "model" ? "WRF-only comparison, not radar." :
        frame.leadMinutes === 0 && product.source !== "spread"
          ? "Radar-derived rain estimate (Z-R conversion)." : "Radar-led prediction, not a future observation.";
      const weights = product.source === "spread"
        ? `Spread is zero through +60 min by construction, not confidence. ${
          product.levels[0] === 0
            ? "The lowest legend bin includes zero; transparent areas have no valid spread data."
            : `Values below ${product.levels[0]} mm/h and missing data are transparent; regenerate for a zero-inclusive scale.`}`
        : `Radar ${Math.round(frame.radarWeight * 100)}% / WRF ${Math.round(frame.modelWeight * 100)}%.`;
      const method = product.source === "model" ? "WRF rain rates interpolated to the displayed valid time; radar motion is not used" : manifest.motion;
      const caveat = product.source === "model" ? "Model spread is not calibrated uncertainty." :
        "Rainfall is estimated from reflectivity, not calibrated; spread is not calibrated uncertainty.";
      return `${source} ${stale ? "STALE RADAR / REGENERATE. " : ""}` +
        `Radar input: ${manifest.analysisTime} (${Math.floor(age / 60000)} min old). ` +
        `Valid: ${frame.validTime} (+${frame.leadMinutes} min). ${weights} ` +
        `${product.label}: ${product.description}. ${method}. ${caveat}`;
    }
    const historical = age > 3 * 60 * 60 * 1000 ? " HISTORICAL / NOT CURRENT." : "";
    return `WRF model-based extrapolation, not radar observations.${historical} ` +
      `Input: ${manifest.analysisTime}. Valid: ${frame.validTime} (+${frame.leadMinutes} min). ` +
      `${product.label}: ${product.description}. ${manifest.motion}. ` +
      "No storm growth or decay is predicted. Semi-ensemble spread is not calibrated uncertainty.";
  }

  function present(frame) {
    const product = currentProduct();
    const age = Math.abs(Date.now() - Date.parse(manifest.analysisTime));
    const terrain = product.source?.startsWith("terrain");
    const freshness = manifest.radar
      ? age > manifest.radar.freshnessLimitMinutes * 60000 ? "STALE RADAR / REGENERATE" :
        terrain ? "experimental terrain" :
        product.source === "model" ? "model-only comparison" : product.source === "radar" ? "radar-only" : "radar-led"
      : age > 10800000 ? "HISTORICAL / NOT CURRENT" : "model-based";
    const contribution = manifest.radar && product.source !== "spread" && !terrain
      ? ` | radar ${Math.round(frame.radarWeight * 100)}% / WRF ${Math.round(frame.modelWeight * 100)}%` : "";
    mapLabel.textContent = `${product.label} | ${frame.validTime} | +${frame.leadMinutes} min | ${freshness}${contribution}`;
    status.textContent = describe(frame) +
      (manifest.terrain?.status === "unavailable" ? ` Experimental terrain unavailable: ${manifest.terrain.error}.` : "") +
      (refreshError ? ` Automatic update check failed: ${refreshError}` : "");
  }

  async function showFrame(index) {
    const id = ++requestId;
    const product = currentProduct();
    const frame = product.frames[index];
    let failed = false;
    loading = true;
    controls();
    status.textContent = `Loading +${frame.leadMinutes} min...`;
    const candidate = L.imageOverlay(new URL(frame.image, manifestUrl).href, manifest.bounds, {
      opacity: Number(opacity.value),
      zIndex: 350,
      attribution: (manifest.radar ? "Radar / WRF / pySTEPS (experimental)" : "WRF / pySTEPS (experimental)") +
        (product.source?.startsWith("terrain") ? " | Terrain: Mapzen / LINZ / USGS / NOAA" : ""),
      crossOrigin: "anonymous",
      interactive: false,
    });
    try {
      // Keep the new image invisible until loaded so time and imagery change together.
      candidate.setOpacity(0);
      await new Promise((resolve, reject) => {
        const timeout = setTimeout(() => {
          reject(new Error(`Timed out loading forecast frame: ${frame.image}`));
        }, 15000);
        candidate.once("load", () => { clearTimeout(timeout); resolve(); });
        candidate.once("error", () => {
          clearTimeout(timeout);
          reject(new Error(`Could not load forecast frame: ${frame.image}`));
        });
        candidate.addTo(map);
      });
      if (id !== requestId || !active) {
        candidate.remove();
        return;
      }
      layer?.remove();
      layer = candidate;
      layer.setOpacity(Number(opacity.value));
      time.value = String(index);
      present(frame);
    } catch (error) {
      candidate.remove();
      if (id === requestId && active) {
        failed = true;
        stop();
        layer?.remove();
        layer = undefined;
        mapLabel.textContent = "Forecast frame unavailable";
        status.textContent = `Rain forecast error: ${error.message}`;
      }
    } finally {
      if (id === requestId) {
        loading = false;
        controls();
        if (failed) void refreshForecast();
      }
    }
  }

  function validate(data) {
    const validDate = (value) => typeof value === "string" && Number.isFinite(Date.parse(value));
    const validImage = (value) => typeof value === "string" &&
      /^runs\/[a-zA-Z0-9_-]+\/[a-zA-Z0-9_-]+\.png$/.test(value);
    const single = data?.schemaVersion === 1 && data.product === "wrf-pysteps-extrapolation";
    const ensemble = data?.schemaVersion === 2 && data.product === "wrf-pysteps-semi-ensemble";
    const radar = data?.schemaVersion === 3 && data.product === "radar-wrf-pysteps-blend";
    if ((!single && !ensemble && !radar) ||
        !validDate(data.analysisTime) || typeof data.motion !== "string" ||
        !Array.isArray(data.bounds) || data.bounds.length !== 2 ||
        !data.bounds.every((point) => Array.isArray(point) && point.length === 2 &&
          point.every(Number.isFinite)) ||
        data.bounds[0][0] >= data.bounds[1][0] || data.bounds[0][1] >= data.bounds[1][1] ||
        data.bounds[0][0] < -85.051129 || data.bounds[1][0] > 85.051129 ||
        data.bounds[0][1] < -180 || data.bounds[1][1] > 360 ||
        data.bounds[1][1] - data.bounds[0][1] > 180) {
      throw new Error("Invalid rain forecast manifest. Regenerate it with tools\\generate_rain_nowcast.py.");
    }
    if (single) {
      data.products = [{
        id: "single", label: "Single WRF snapshot", description: data.method, units: data.units,
        levels: data.levels, colors: data.colors, frames: data.frames,
      }];
    }
    if (!Array.isArray(data.products) || !data.products.length ||
        new Set(data.products.map((item) => item.id)).size !== data.products.length ||
        !data.products.every((item) => typeof item.id === "string" &&
          typeof item.label === "string" && typeof item.description === "string" &&
          item.units === (radar && item.source === "terrain-uplift" ? "m/s" :
            radar && item.source === "terrain-factor" ? "%" : "mm/h") &&
          Array.isArray(item.levels) && Array.isArray(item.colors) &&
          item.levels.length > 0 && item.levels.length === item.colors.length &&
          item.levels.every((level, i) => Number.isFinite(level) && (i === 0 || level > item.levels[i - 1])) &&
          item.colors.every((color) => /^#[0-9a-f]{6}$/i.test(color)) &&
          Array.isArray(item.frames) && item.frames.length > 0 &&
          item.frames.length === data.products[0].frames.length &&
          item.frames.every((frame, i) => validDate(frame.validTime) && validImage(frame.image) &&
            Number.isFinite(frame.leadMinutes) && frame.leadMinutes >= 0 &&
            (i === 0 || frame.leadMinutes > item.frames[i - 1].leadMinutes) &&
            frame.validTime === data.products[0].frames[i].validTime &&
            Date.parse(frame.validTime) === Date.parse(data.analysisTime) + frame.leadMinutes * 60000))) {
      throw new Error("Invalid or unaligned rain forecast products.");
    }
    if (ensemble && (!Array.isArray(data.members) || data.members.length < 2 ||
        new Set(data.members.map((member) => member.dataset)).size !== data.members.length ||
        !data.members.every((member) => typeof member.label === "string" &&
          validDate(member.modelCycle) && member.validTime === data.analysisTime &&
          member.windReference === "earth" && member.windHeightMetres === 100 &&
          typeof member.windReferenceEvidence === "string"))) {
      throw new Error("Invalid ensemble membership or wind-reference provenance.");
    }
    if (radar && (!data.radar || data.radar.freshnessLimitMinutes !== 20 ||
        data.radar.zrA !== 200 || data.radar.zrB !== 1.6 ||
        !Array.isArray(data.radar.scanTimes) || data.radar.scanTimes.length < 3 ||
        data.radar.scanTimes.at(-1) !== data.analysisTime ||
        !data.radar.scanTimes.every((stamp, i) => validDate(stamp) &&
          (i === 0 || Date.parse(stamp) > Date.parse(data.radar.scanTimes[i - 1]))) ||
        data.radar.motion?.wrfWindUsed !== false ||
        !Array.isArray(data.members) || data.members.length !== 6 ||
        new Set(data.members.map((member) => member.dataset)).size !== 6 ||
        !data.members.every((member) => typeof member.label === "string" &&
          validDate(member.modelCycle) && member.windUsed === false &&
          Array.isArray(member.validTimes) && member.validTimes.every(validDate)) ||
        !data.products.every((product) => ["radar", "model", "blend", "spread",
          "terrain", "terrain-spread", "terrain-uplift", "terrain-factor"].includes(product.source) &&
          product.frames.every((frame) => {
            if (product.source === "spread" || product.source.startsWith("terrain")) {
              return frame.radarWeight === null && frame.modelWeight === null;
            }
            const expected = product.source === "model" ? 1 : product.source === "radar" ? 0 :
              Math.min(0.5, Math.max(0, (frame.leadMinutes - 60) / 120));
            return frame.modelWeight === expected && frame.radarWeight === 1 - expected;
          })))) {
      throw new Error("Invalid radar provenance or radar/WRF weighting.");
    }
    if (radar) {
      const terrainSources = ["terrain", "terrain-spread", "terrain-uplift", "terrain-factor"];
      const hasTerrain = data.products.some((product) => terrainSources.includes(product.source));
      if ((data.terrain && !["disabled", "unavailable", "available"].includes(data.terrain.status)) ||
          (data.terrain?.status === "unavailable" && typeof data.terrain.error !== "string") ||
          (hasTerrain !== (data.terrain?.status === "available")) ||
          (hasTerrain && (data.terrain.experimental !== true || data.terrain.motionChanged !== false ||
            data.terrain.windReference !== "earth" ||
            data.terrain.parameters?.minimumFactor !== 0.5 || data.terrain.parameters?.maximumFactor !== 2 ||
            !Array.isArray(data.terrain.parameters.windHeightsMetresAGL) ||
            data.terrain.parameters.windHeightsMetresAGL.join(",") !== "10,100" ||
            !data.terrain.fields || typeof data.terrain.dem?.attribution !== "string" ||
            !Array.isArray(data.terrain.limitations) || !data.terrain.limitations.every((item) => typeof item === "string") ||
            !Array.isArray(data.terrain.members) || data.terrain.members.length !== 6 ||
            !data.members.every((member) => data.terrain.members.some((item) =>
              item.dataset === member.dataset && item.modelCycle === member.modelCycle &&
              Array.isArray(item.validTimes) && item.validTimes.join(",") === member.validTimes.join(","))) ||
            !terrainSources.every((source) => data.products.some((product) => product.source === source))))) {
        throw new Error("Invalid experimental terrain provenance.");
      }
    }
    return data;
  }

  async function fetchManifest() {
    const response = await fetch(manifestUrl, { cache: "no-store", signal: AbortSignal.timeout(15000) });
    if (!response.ok) throw new Error(`Forecast not available (HTTP ${response.status}).`);
    return validate(await response.json());
  }

  async function load(data = undefined, preserveSelection = false) {
    const previousProduct = preserveSelection && manifest ? productSelect.value : undefined;
    const previousLead = preserveSelection && manifest ? currentProduct().frames[Number(time.value)].leadMinutes : 0;
    const wasPlaying = preserveSelection && timer !== undefined;
    const id = ++requestId;
    stop();
    refreshError = "";
    loading = true;
    manifest = undefined;
    layer?.remove();
    layer = undefined;
    legend.remove();
    controls();
    status.textContent = "Loading rain nowcast...";
    try {
      data = data || await fetchManifest();
      if (id !== requestId || !active) return;
      manifest = data;
      document.getElementById("rainHeading").textContent = data.radar ? "Radar-led rain nowcast" : "WRF model-only prediction";
      productSelect.replaceChildren(...data.products.map((product) => {
        const option = document.createElement("option");
        option.value = product.id;
        option.textContent = product.label;
        return option;
      }));
      if (data.products.some((product) => product.id === previousProduct)) productSelect.value = previousProduct;
      provenance.textContent = data.radar
        ? `Observed radar scans:\n${data.radar.scanTimes.join("\n")}\n\n${data.radar.conversion}.\n` +
          `${data.motion}.\nPair durations: ${data.radar.motion.pairMinutes.join(", ")} min; ` +
          `tracked vectors: ${data.radar.motion.trackedVectorsPerPair.join(", ")}.\n` +
          "100% radar through +60 min, then WRF reaches 50% at +120 min. No model fill outside radar coverage.\n" +
          "GitHub Pages is scheduled to update about every 10 min; local output requires regeneration. Stale after 20 min.\n\n" +
          data.members.map((member) => `${member.label}: cycle ${member.modelCycle}; ` +
            `rain guidance at ${member.validTimes.join(", ")}; winds not used in base blend.`).join("\n")
        : data.members
        ? `${data.members.length} correlated, equally weighted WRF members.\n` +
          "u > 0: east; v > 0: north. Advection uses motion TOWARD, not meteorological FROM.\n" +
          "Earth-relative feed components are not rotated again as native WRF grid winds.\n" +
          "100 m winds are a storm-motion proxy. Mean/spread require all members at each pixel.\n\n" +
          data.members.map((member) => `${member.label}: cycle ${member.modelCycle}; ` +
            `valid ${member.validTime}; wind: ${member.windReferenceEvidence}`).join("\n")
        : `${data.motion}.\n${data.windReferenceEvidence || "Wind reference remains an explicit assumption."}`;
      if (data.terrain?.status === "available") {
        provenance.textContent += "\n\nEXPERIMENTAL TERRAIN ADJUSTMENT (separate products; base blend unchanged)\n" +
          `${data.terrain.method}.\n${data.terrain.wrfRole}.\n` +
          "Winds: 25% at 10 m + 75% at 100 m AGL, earth-relative; used for uplift, not radar motion.\n" +
          `Inputs: ${Object.keys(data.terrain.fields).join(", ")}.\n` +
          `Parameters: ${JSON.stringify(data.terrain.parameters)}.\n` +
          `${data.terrain.dem.source}: ${data.terrain.dem.processing}; ${data.terrain.dem.groundDistance}.\n` +
          `${data.terrain.dem.attribution}\nLicence / sources: ${data.terrain.dem.license}\n` +
          data.terrain.limitations.join("\n");
      } else if (data.terrain?.status === "unavailable") {
        provenance.textContent += `\n\nExperimental terrain products unavailable: ${data.terrain.error}`;
      }
      time.replaceChildren(...data.products[0].frames.map((frame, i) => {
        const option = document.createElement("option");
        option.value = String(i);
        option.textContent = `+${frame.leadMinutes} min | ${frame.validTime}`;
        return option;
      }));
      legend.addTo(map);
      if (!preserveSelection) map.fitBounds(data.bounds);
      const index = Math.max(0, currentProduct().frames.findIndex((frame) => frame.leadMinutes === previousLead));
      await showFrame(index);
      if (wasPlaying && active && manifest === data && layer) {
        play.textContent = "Stop forecast";
        timer = setTimeout(advance, 700);
      }
    } catch (error) {
      if (id === requestId && active) status.textContent = `Rain forecast error: ${error.message}`;
    } finally {
      if (id === requestId) {
        loading = false;
        controls();
      }
    }
  }

  async function refreshForecast() {
    if (!active || !manifest || loading || refreshing) return;
    refreshing = true;
    const previous = manifest;
    try {
      const data = await fetchManifest();
      if (!active || manifest !== previous || loading) return;
      refreshError = "";
      if (data.products[0].frames[0].image !== previous.products[0].frames[0].image) {
        await load(data, true);
      } else if (layer) {
        present(currentProduct().frames[Number(time.value)]);
      }
    } catch (error) {
      if (active && manifest === previous) {
        refreshError = error.message;
        if (layer && !loading) present(currentProduct().frames[Number(time.value)]);
        else if (!loading) status.textContent = `Automatic update check failed: ${refreshError}`;
      }
    } finally {
      refreshing = false;
    }
  }

  async function advance() {
    const index = (Number(time.value) + 1) % currentProduct().frames.length;
    const expectedRequest = requestId + 1;
    await showFrame(index);
    if (timer !== undefined && active && requestId === expectedRequest) {
      timer = setTimeout(advance, 700);
    }
  }

  mode.addEventListener("change", () => {
    active = mode.value === "rain";
    stop();
    requestId += 1;
    loading = false;
    panel.hidden = !active;
    document.body.classList.toggle("rain-forecast-mode", active);
    onVisibilityChange(active);
    if (active) {
      void load();
    } else {
      layer?.remove();
      layer = undefined;
      legend.remove();
    }
  });
  time.addEventListener("change", () => {
    stop();
    void showFrame(Number(time.value));
  });
  productSelect.addEventListener("change", () => {
    stop();
    layer?.remove();
    layer = undefined;
    legend.remove();
    legend.addTo(map);
    void showFrame(Number(time.value));
  });
  play.addEventListener("click", () => {
    if (timer !== undefined) {
      stop();
    } else {
      play.textContent = "Stop forecast";
      timer = setTimeout(advance, 0);
    }
  });
  reload.addEventListener("click", () => { void load(); });
  opacity.addEventListener("input", () => layer?.setOpacity(Number(opacity.value)));
  setInterval(() => {
    if (active && manifest && layer && !loading) present(currentProduct().frames[Number(time.value)]);
    void refreshForecast();
  }, 60000);
  controls();
}
