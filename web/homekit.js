/* ==========================================================================
   Sentinella — HomeKit Bridge Configuration Page
   Vanilla ES5/ES6, zero external dependencies, strict DOM textContent safety.
   Includes a self-contained ISO/IEC 18004 QR Code encoder (V1-V3, ECC M,
   Alphanumeric & Byte modes, RS GF(256), 8 masks + penalty, BCH format info).
   ========================================================================== */

(function () {
    "use strict";

    var API_URL = "./api/homekit.cgi";
    var MAX_ACCESSORIES_DEFAULT = 149;
    var VALID_KINDS = ["contact", "cover", "light", "outlet"];
    var THEME_KEY = "sentinella_theme";
    var LANG_KEY = "sentinella_lang";
    var LEGACY_LANG_KEY = "sentinella.language";
    var SVG_NS = "http://www.w3.org/2000/svg";

    /* ----------------------------------------------------------------------
       Self-contained QR Code Encoder (Versions 1..3, ECC Level M)
       ---------------------------------------------------------------------- */
    var QR = (function () {
        var ALPHANUM_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:";

        // Version specs for ECC Level M (all single-block for V1..V3).
        var VERSION_SPECS = {
            1: { size: 21, dataBytes: 16, ecBytes: 10, align: [] },
            2: { size: 25, dataBytes: 28, ecBytes: 16, align: [18] },
            3: { size: 29, dataBytes: 44, ecBytes: 26, align: [22] }
        };

        // GF(256) with primitive polynomial 0x11D.
        var EXP = new Array(512);
        var LOG = new Array(256);
        (function initGF() {
            var x = 1;
            var i;
            for (i = 0; i < 255; i++) {
                EXP[i] = x;
                LOG[x] = i;
                x <<= 1;
                if (x & 0x100) {
                    x ^= 0x11d;
                }
            }
            for (i = 255; i < 512; i++) {
                EXP[i] = EXP[i - 255];
            }
        })();

        function gfMul(a, b) {
            if (a === 0 || b === 0) {
                return 0;
            }
            return EXP[LOG[a] + LOG[b]];
        }

        function rsGeneratorPoly(degree) {
            var poly = [1];
            var i, j, root;
            for (i = 0; i < degree; i++) {
                root = EXP[i];
                var next = new Array(poly.length + 1);
                for (j = 0; j < next.length; j++) {
                    next[j] = 0;
                }
                for (j = 0; j < poly.length; j++) {
                    next[j] ^= poly[j];
                    next[j + 1] ^= gfMul(poly[j], root);
                }
                poly = next;
            }
            return poly;
        }

        function rsEncode(data, ecCount) {
            var gen = rsGeneratorPoly(ecCount);
            var rem = new Array(ecCount);
            var i, j, factor;
            for (i = 0; i < ecCount; i++) {
                rem[i] = 0;
            }
            for (i = 0; i < data.length; i++) {
                factor = data[i] ^ rem[0];
                rem.shift();
                rem.push(0);
                if (factor !== 0) {
                    for (j = 0; j < ecCount; j++) {
                        rem[j] ^= gfMul(gen[j + 1], factor);
                    }
                }
            }
            return rem;
        }

        function isAlphanumeric(text) {
            var i;
            for (i = 0; i < text.length; i++) {
                if (ALPHANUM_CHARS.indexOf(text.charAt(i)) === -1) {
                    return false;
                }
            }
            return true;
        }

        function utf8Bytes(str) {
            var bytes = [];
            var i, c, next;
            for (i = 0; i < str.length; i++) {
                c = str.charCodeAt(i);
                if (c < 0x80) {
                    bytes.push(c);
                } else if (c < 0x800) {
                    bytes.push(0xc0 | (c >> 6));
                    bytes.push(0x80 | (c & 0x3f));
                } else if (c >= 0xd800 && c <= 0xdbff && i + 1 < str.length) {
                    next = str.charCodeAt(i + 1);
                    if (next >= 0xdc00 && next <= 0xdfff) {
                        c = 0x10000 + (((c - 0xd800) << 10) | (next - 0xdc00));
                        i++;
                        bytes.push(0xf0 | (c >> 18));
                        bytes.push(0x80 | ((c >> 12) & 0x3f));
                        bytes.push(0x80 | ((c >> 6) & 0x3f));
                        bytes.push(0x80 | (c & 0x3f));
                    } else {
                        bytes.push(0xef, 0xbf, 0xbd);
                    }
                } else {
                    bytes.push(0xe0 | (c >> 12));
                    bytes.push(0x80 | ((c >> 6) & 0x3f));
                    bytes.push(0x80 | (c & 0x3f));
                }
            }
            return bytes;
        }

        function pushBits(bits, value, count) {
            var i;
            for (i = count - 1; i >= 0; i--) {
                bits.push((value >>> i) & 1);
            }
        }

        function selectVersion(mode, length) {
            var v, spec, avail, needed;
            for (v = 1; v <= 3; v++) {
                spec = VERSION_SPECS[v];
                avail = spec.dataBytes * 8;
                if (mode === "alnum") {
                    needed = 4 + 9 + Math.floor(length / 2) * 11 + (length % 2 === 1 ? 6 : 0);
                } else {
                    needed = 4 + 8 + length * 8;
                }
                if (needed <= avail) {
                    return v;
                }
            }
            return 0;
        }

        function encodeDataCodewords(text, mode, version) {
            var spec = VERSION_SPECS[version];
            var totalBits = spec.dataBytes * 8;
            var bits = [];
            var i, v1, v2, bytes;

            if (mode === "alnum") {
                pushBits(bits, 2, 4); // Alphanumeric mode indicator 0010
                pushBits(bits, text.length, 9);
                for (i = 0; i < text.length; i += 2) {
                    v1 = ALPHANUM_CHARS.indexOf(text.charAt(i));
                    if (i + 1 < text.length) {
                        v2 = ALPHANUM_CHARS.indexOf(text.charAt(i + 1));
                        pushBits(bits, v1 * 45 + v2, 11);
                    } else {
                        pushBits(bits, v1, 6);
                    }
                }
            } else {
                bytes = utf8Bytes(text);
                pushBits(bits, 4, 4); // Byte mode indicator 0100
                pushBits(bits, bytes.length, 8);
                for (i = 0; i < bytes.length; i++) {
                    pushBits(bits, bytes[i], 8);
                }
            }

            // Terminator (up to 4 zero bits).
            var termLen = Math.min(4, totalBits - bits.length);
            pushBits(bits, 0, termLen);

            // Pad to byte boundary.
            while (bits.length % 8 !== 0) {
                bits.push(0);
            }

            var codewords = [];
            var b;
            for (i = 0; i < bits.length; i += 8) {
                b = 0;
                for (var k = 0; k < 8; k++) {
                    b = (b << 1) | bits[i + k];
                }
                codewords.push(b);
            }

            var padBytes = [0xec, 0x11];
            var padIdx = 0;
            while (codewords.length < spec.dataBytes) {
                codewords.push(padBytes[padIdx % 2]);
                padIdx++;
            }

            return codewords;
        }

        function createMatrix(size, fill) {
            var m = new Array(size);
            var r, c;
            for (r = 0; r < size; r++) {
                m[r] = new Array(size);
                for (c = 0; c < size; c++) {
                    m[r][c] = fill;
                }
            }
            return m;
        }

        function placeFinder(modules, isFunc, size, row, col) {
            var r, c, mr, mc, inOuter, inInner, dark;
            for (r = -1; r <= 7; r++) {
                for (c = -1; c <= 7; c++) {
                    mr = row + r;
                    mc = col + c;
                    if (mr < 0 || mr >= size || mc < 0 || mc >= size) {
                        continue;
                    }
                    inOuter = r >= 0 && r <= 6 && c >= 0 && c <= 6;
                    inInner = r >= 2 && r <= 4 && c >= 2 && c <= 4;
                    dark = inOuter && (r === 0 || r === 6 || c === 0 || c === 6 || inInner);
                    modules[mr][mc] = dark ? 1 : 0;
                    isFunc[mr][mc] = true;
                }
            }
        }

        function placeAlignment(modules, isFunc, centerR, centerC) {
            var r, c, dist;
            for (r = -2; r <= 2; r++) {
                for (c = -2; c <= 2; c++) {
                    dist = Math.max(Math.abs(r), Math.abs(c));
                    modules[centerR + r][centerC + c] = (dist === 0 || dist === 2) ? 1 : 0;
                    isFunc[centerR + r][centerC + c] = true;
                }
            }
        }

        function formatInfoBits(mask) {
            // ECC Level M = 00 (binary)
            var data = (0 << 3) | (mask & 7);
            var rem = data << 10;
            var poly = 0x537;
            var i;
            for (i = 14; i >= 10; i--) {
                if ((rem >>> i) & 1) {
                    rem ^= poly << (i - 10);
                }
            }
            return ((data << 10) | rem) ^ 0x5412;
        }

        function drawFormatInfo(modules, isFunc, size, mask) {
            var bits = formatInfoBits(mask);
            var i, bit;

            // First copy (top-left)
            for (i = 0; i <= 5; i++) {
                bit = (bits >>> (14 - i)) & 1;
                modules[8][i] = bit;
                isFunc[8][i] = true;
            }
            modules[8][7] = (bits >>> 8) & 1;
            isFunc[8][7] = true;
            modules[8][8] = (bits >>> 7) & 1;
            isFunc[8][8] = true;
            modules[7][8] = (bits >>> 6) & 1;
            isFunc[7][8] = true;
            for (i = 0; i <= 5; i++) {
                bit = (bits >>> i) & 1;
                modules[i][8] = bit;
                isFunc[i][8] = true;
            }

            // Second copy (bottom-left and top-right)
            for (i = 0; i <= 6; i++) {
                bit = (bits >>> (14 - i)) & 1;
                modules[size - 1 - i][8] = bit;
                isFunc[size - 1 - i][8] = true;
            }
            for (i = 0; i <= 7; i++) {
                bit = (bits >>> (7 - i)) & 1;
                modules[8][size - 8 + i] = bit;
                isFunc[8][size - 8 + i] = true;
            }
        }

        function maskBit(mask, r, c) {
            switch (mask) {
                case 0: return (r + c) % 2 === 0;
                case 1: return r % 2 === 0;
                case 2: return c % 3 === 0;
                case 3: return (r + c) % 3 === 0;
                case 4: return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0;
                case 5: return ((r * c) % 2) + ((r * c) % 3) === 0;
                case 6: return (((r * c) % 2) + ((r * c) % 3)) % 2 === 0;
                case 7: return (((r + c) % 2) + ((r * c) % 3)) % 2 === 0;
                default: return false;
            }
        }

        function penaltyScore(modules, size) {
            var score = 0;
            var r, c, runColor, runLen, i, p;

            // Rule 1: Runs of >= 5 identical modules in rows and columns.
            for (r = 0; r < size; r++) {
                runColor = modules[r][0];
                runLen = 1;
                for (c = 1; c < size; c++) {
                    if (modules[r][c] === runColor) {
                        runLen++;
                    } else {
                        if (runLen >= 5) {
                            score += 3 + (runLen - 5);
                        }
                        runColor = modules[r][c];
                        runLen = 1;
                    }
                }
                if (runLen >= 5) {
                    score += 3 + (runLen - 5);
                }
            }
            for (c = 0; c < size; c++) {
                runColor = modules[0][c];
                runLen = 1;
                for (r = 1; r < size; r++) {
                    if (modules[r][c] === runColor) {
                        runLen++;
                    } else {
                        if (runLen >= 5) {
                            score += 3 + (runLen - 5);
                        }
                        runColor = modules[r][c];
                        runLen = 1;
                    }
                }
                if (runLen >= 5) {
                    score += 3 + (runLen - 5);
                }
            }

            // Rule 2: 2x2 blocks of same color.
            for (r = 0; r < size - 1; r++) {
                for (c = 0; c < size - 1; c++) {
                    var v = modules[r][c];
                    if (v === modules[r][c + 1] && v === modules[r + 1][c] && v === modules[r + 1][c + 1]) {
                        score += 3;
                    }
                }
            }

            // Rule 3: Finder-like 1:1:3:1:1 patterns with 4 light modules on either side.
            var patA = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0];
            var patB = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1];
            for (r = 0; r < size; r++) {
                for (c = 0; c <= size - 11; c++) {
                    var matchA = true, matchB = true;
                    for (i = 0; i < 11; i++) {
                        p = modules[r][c + i];
                        if (p !== patA[i]) matchA = false;
                        if (p !== patB[i]) matchB = false;
                    }
                    if (matchA || matchB) score += 40;
                }
            }
            for (c = 0; c < size; c++) {
                for (r = 0; r <= size - 11; r++) {
                    var colA = true, colB = true;
                    for (i = 0; i < 11; i++) {
                        p = modules[r + i][c];
                        if (p !== patA[i]) colA = false;
                        if (p !== patB[i]) colB = false;
                    }
                    if (colA || colB) score += 40;
                }
            }

            // Rule 4: Dark module balance relative to 50%.
            var darkCount = 0;
            for (r = 0; r < size; r++) {
                for (c = 0; c < size; c++) {
                    if (modules[r][c]) darkCount++;
                }
            }
            var total = size * size;
            var pct = (darkCount * 100) / total;
            var diff = Math.abs(pct - 50);
            score += Math.floor(diff / 5) * 10;

            return score;
        }

        function buildBaseMatrix(version, spec) {
            var size = spec.size;
            var modules = createMatrix(size, 0);
            var isFunc = createMatrix(size, false);
            var i;

            placeFinder(modules, isFunc, size, 0, 0);
            placeFinder(modules, isFunc, size, 0, size - 7);
            placeFinder(modules, isFunc, size, size - 7, 0);

            // Timing patterns.
            for (i = 8; i < size - 8; i++) {
                var bit = i % 2 === 0 ? 1 : 0;
                modules[6][i] = bit;
                isFunc[6][i] = true;
                modules[i][6] = bit;
                isFunc[i][6] = true;
            }

            // Alignment patterns (V2: (18,18), V3: (22,22)).
            for (i = 0; i < spec.align.length; i++) {
                placeAlignment(modules, isFunc, spec.align[i], spec.align[i]);
            }

            // Dark module.
            modules[4 * version + 9][8] = 1;
            isFunc[4 * version + 9][8] = true;

            // Reserve format info modules.
            drawFormatInfo(modules, isFunc, size, 0);

            return { modules: modules, isFunc: isFunc };
        }

        function placeDataBits(modules, isFunc, size, codewords) {
            var bitIndex = 0;
            var totalBits = codewords.length * 8;
            var col = size - 1;
            var upward = true;
            var r, offset, c, bit;

            while (col > 0) {
                if (col === 6) {
                    col--;
                }
                for (var step = 0; step < size; step++) {
                    r = upward ? size - 1 - step : step;
                    for (offset = 0; offset < 2; offset++) {
                        c = col - offset;
                        if (isFunc[r][c]) {
                            continue;
                        }
                        if (bitIndex < totalBits) {
                            bit = (codewords[bitIndex >>> 3] >>> (7 - (bitIndex & 7))) & 1;
                            bitIndex++;
                        } else {
                            bit = 0; // Remainder bits
                        }
                        modules[r][c] = bit;
                    }
                }
                upward = !upward;
                col -= 2;
            }
        }

        function encode(text) {
            if (typeof text !== "string" || text.length === 0) {
                throw new Error("QR payload must be a non-empty string");
            }
            var mode = isAlphanumeric(text) ? "alnum" : "byte";
            var len = mode === "alnum" ? text.length : utf8Bytes(text).length;
            var version = selectVersion(mode, len);
            if (!version) {
                throw new Error("QR payload exceeds Version 3 ECC M capacity");
            }

            var spec = VERSION_SPECS[version];
            var size = spec.size;
            var dataCodewords = encodeDataCodewords(text, mode, version);
            var ecCodewords = rsEncode(dataCodewords, spec.ecBytes);
            var allCodewords = dataCodewords.concat(ecCodewords);

            var base = buildBaseMatrix(version, spec);
            placeDataBits(base.modules, base.isFunc, size, allCodewords);

            var bestMask = 0;
            var bestScore = Infinity;
            var bestModules = null;
            var m, r, c, candidate, score;

            for (m = 0; m < 8; m++) {
                candidate = createMatrix(size, 0);
                for (r = 0; r < size; r++) {
                    for (c = 0; c < size; c++) {
                        var val = base.modules[r][c];
                        if (!base.isFunc[r][c] && maskBit(m, r, c)) {
                            val ^= 1;
                        }
                        candidate[r][c] = val;
                    }
                }
                drawFormatInfo(candidate, base.isFunc, size, m);
                score = penaltyScore(candidate, size);
                if (score < bestScore) {
                    bestScore = score;
                    bestMask = m;
                    bestModules = candidate;
                }
            }

            return {
                version: version,
                mode: mode,
                mask: bestMask,
                size: size,
                ecc: "M",
                modules: bestModules
            };
        }

        function toSvgElement(payload, quietZone) {
            var qz = typeof quietZone === "number" ? quietZone : 4;
            var qr = encode(payload);
            var size = qr.size;
            var dim = size + qz * 2;
            var svg = document.createElementNS(SVG_NS, "svg");
            svg.setAttribute("xmlns", SVG_NS);
            svg.setAttribute("viewBox", "0 0 " + dim + " " + dim);
            svg.setAttribute("shape-rendering", "crispEdges");
            svg.setAttribute("role", "img");
            svg.setAttribute("aria-label", "HomeKit QR code");

            var bg = document.createElementNS(SVG_NS, "rect");
            bg.setAttribute("x", "0");
            bg.setAttribute("y", "0");
            bg.setAttribute("width", String(dim));
            bg.setAttribute("height", String(dim));
            bg.setAttribute("fill", "#ffffff");
            svg.appendChild(bg);

            var d = [];
            var r, c, start;
            for (r = 0; r < size; r++) {
                c = 0;
                while (c < size) {
                    if (qr.modules[r][c]) {
                        start = c;
                        while (c < size && qr.modules[r][c]) {
                            c++;
                        }
                        d.push("M" + (start + qz) + "," + (r + qz) + "h" + (c - start) + "v1h-" + (c - start) + "z");
                    } else {
                        c++;
                    }
                }
            }

            var path = document.createElementNS(SVG_NS, "path");
            path.setAttribute("d", d.join(""));
            path.setAttribute("fill", "#000000");
            svg.appendChild(path);

            return svg;
        }

        return {
            encode: encode,
            toSvgElement: toSvgElement,
            formatInfoBits: formatInfoBits,
            rsEncode: rsEncode
        };
    })();

    // Expose for optional unit testing in non-browser Node environments.
    if (typeof module !== "undefined" && module.exports) {
        module.exports = { QR: QR };
        return;
    }

    /* ----------------------------------------------------------------------
       Internationalization (EN / DE)
       ---------------------------------------------------------------------- */
    var I18N = {
        en: {
            pageTitle: "SENTINELLA · HomeKit Bridge",
            pageSub: "HomeKit Bridge",
            skipToContent: "Skip to content",
            backDashboard: "\u2190 Dashboard",
            languageLabel: "Language",
            themeLabel: "Color theme",
            lightTheme: "Light theme",
            darkTheme: "Dark theme",
            retry: "Retry",
            sec01Title: "Pairing & Status",
            exportedLabel: "Exported accessories",
            configNumber: "Config (c#)",
            bridgePort: "Port",
            bridgeName: "Bridge",
            pairingsCount: "Pairings",
            pairingCodeTitle: "Apple Home Setup",
            alreadyPaired: "Already paired",
            pairedNote: "This bridge is already paired with Apple Home. Resetting pairing clears all controllers and generates a new setup code.",
            showSetupCode: "Show setup code & QR",
            hideSetupCode: "Hide setup code & QR",
            setupCodeLabel: "Setup Code",
            setupHint: "Open the Apple Home app, tap Add Accessory, and scan this code or enter the 8-digit PIN.",
            noQr: "No QR code",
            qrError: "QR encode error",
            statePaired: "PAIRED",
            stateReady: "READY",
            stateStopped: "STOPPED",
            stateNotInstalled: "NOT INSTALLED",
            sec02Title: "Controls",
            sec02Desc: "Manage the sentinella-hap bridge service and pairing state.",
            btnReload: "Reload (SIGHUP)",
            btnStart: "Start",
            btnStop: "Stop",
            btnResetPairing: "Reset Pairing",
            confirmResetTitle: "Reset HomeKit Pairing?",
            confirmResetDesc: "All paired Apple Home controllers will be removed and a new setup code will be generated. You must re-pair the bridge in Apple Home.",
            btnCancel: "Cancel",
            btnConfirmReset: "Yes, reset pairing",
            sec03Title: "Channels & Mapping",
            sec03Desc: "Select which CCU3 channels to expose to Apple Home and choose their accessory type.",
            searchPlaceholder: "Search name, address, HSS type...",
            searchAria: "Search channels",
            filterAria: "Filter channels",
            filterAll: "All",
            filterSelected: "Selected",
            filterContact: "Contact",
            filterCover: "Cover",
            filterLight: "Light",
            filterOutlet: "Outlet",
            unsavedChanges: "Unsaved",
            btnRefresh: "Refresh",
            btnSaveReload: "Save & Reload",
            dutyCycleNote: "Contacts (including garage doors such as Tor Garage) are read-only and use zero RF duty cycle. Writable types (Cover, Light, Outlet) send commands via CCU3 and consume RF duty cycle.",
            limitReached: "Maximum of {max} HomeKit accessories reached (HAP bridge limit). Deselect a channel before adding another.",
            tableAria: "CCU3 channels",
            colSelect: "Select",
            colChannel: "Channel",
            colType: "HSS Type",
            colKind: "HomeKit Type",
            colDim: "Dimmable",
            kindContact: "Contact",
            kindCover: "Cover",
            kindLight: "Light",
            kindOutlet: "Outlet",
            dimLabel: "Dimmer",
            badgeRfWrite: "RF write",
            badgeReadOnly: "Read-only",
            badgeSavedOnly: "Saved (not in ReGa)",
            loadingDevices: "Loading channels...",
            noDevicesMatch: "No channels match the current filter.",
            noDevicesFound: "No channels found.",
            notInstalledTitle: "sentinella-hap is not installed",
            notInstalledText: "Install the optional sentinella-hap binary at /usr/local/addons/sentinella/bin/sentinella-hap (and rc.d script /usr/local/etc/config/rc.d/sentinella-hap) to enable the Apple HomeKit Bridge.",
            regaUnavailableTitle: "CCU3 ReGaHSS unavailable",
            regaUnavailableText: "Could not read live channels from the CCU3. Saved whitelist entries remain editable below so you can inspect or remove them.",
            lastErrorTitle: "Bridge error",
            apiErrorTitle: "Could not load HomeKit status",
            msgSaving: "Saving channel whitelist...",
            msgSavedReloaded: "Saved {n} channels and reloaded the bridge.",
            msgSavedStopped: "Saved {n} channels. Bridge is stopped — start it to publish changes.",
            msgSaveError: "Failed to save whitelist: {err}",
            msgReloadOk: "Bridge reloaded (SIGHUP).",
            msgReloadErr: "Reload failed: {err}",
            msgStartOk: "Bridge started.",
            msgStartErr: "Start failed: {err}",
            msgStopOk: "Bridge stopped.",
            msgStopErr: "Stop failed: {err}",
            msgResetOk: "Pairing reset. Scan the new QR code in Apple Home.",
            msgResetErr: "Reset pairing failed: {err}",
            msgWorking: "Working...",
            msgRefreshed: "Channel list refreshed.",
            msgRefreshErr: "Failed to load devices: {err}"
        },
        de: {
            pageTitle: "SENTINELLA · HomeKit-Bridge",
            pageSub: "HomeKit-Bridge",
            skipToContent: "Zum Inhalt springen",
            backDashboard: "\u2190 Dashboard",
            languageLabel: "Sprache",
            themeLabel: "Farbschema",
            lightTheme: "Helles Design",
            darkTheme: "Dunkles Design",
            retry: "Erneut versuchen",
            sec01Title: "Kopplung & Status",
            exportedLabel: "Exportierte Geräte",
            configNumber: "Konfig (c#)",
            bridgePort: "Port",
            bridgeName: "Bridge",
            pairingsCount: "Kopplungen",
            pairingCodeTitle: "Apple Home Einrichtung",
            alreadyPaired: "Bereits gekoppelt",
            pairedNote: "Diese Bridge ist bereits mit Apple Home gekoppelt. Ein Reset entfernt alle gekoppelten Controller und erzeugt einen neuen Setup-Code.",
            showSetupCode: "Setup-Code & QR anzeigen",
            hideSetupCode: "Setup-Code & QR verbergen",
            setupCodeLabel: "Setup-Code",
            setupHint: "Öffne die Apple Home App, tippe auf Gerät hinzufügen und scanne diesen Code oder gib die 8-stellige PIN ein.",
            noQr: "Kein QR-Code",
            qrError: "QR-Kodierfehler",
            statePaired: "GEKOPPELT",
            stateReady: "BEREIT",
            stateStopped: "GESTOPPT",
            stateNotInstalled: "NICHT INSTALLIERT",
            sec02Title: "Steuerung",
            sec02Desc: "Verwalte den sentinella-hap Bridge-Dienst und den Kopplungsstatus.",
            btnReload: "Neu laden (SIGHUP)",
            btnStart: "Starten",
            btnStop: "Stoppen",
            btnResetPairing: "Kopplung zurücksetzen",
            confirmResetTitle: "HomeKit-Kopplung zurücksetzen?",
            confirmResetDesc: "Alle gekoppelten Apple Home Controller werden entfernt und ein neuer Setup-Code wird erstellt. Die Bridge muss in Apple Home neu gekoppelt werden.",
            btnCancel: "Abbrechen",
            btnConfirmReset: "Ja, zurücksetzen",
            sec03Title: "Kanäle & Zuordnung",
            sec03Desc: "Wähle die CCU3-Kanäle für Apple Home aus und lege den Gerätetyp fest.",
            searchPlaceholder: "Name, Adresse oder HSS-Typ suchen...",
            searchAria: "Kanäle suchen",
            filterAria: "Kanäle filtern",
            filterAll: "Alle",
            filterSelected: "Ausgewählt",
            filterContact: "Kontakt",
            filterCover: "Rollladen",
            filterLight: "Licht",
            filterOutlet: "Steckdose",
            unsavedChanges: "Ungespeichert",
            btnRefresh: "Aktualisieren",
            btnSaveReload: "Speichern & Neu laden",
            dutyCycleNote: "Kontakte (inkl. Garagentoren wie Tor Garage) sind schreibgeschützt und benötigen keinen Funk-Duty-Cycle. Schreibbare Typen (Rollladen, Licht, Steckdose) senden Befehle über die CCU3 und verbrauchen Duty-Cycle.",
            limitReached: "Maximum von {max} HomeKit-Geräten erreicht (HAP-Bridge-Limit). Wähle erst einen Kanal ab, um einen weiteren hinzuzufügen.",
            tableAria: "CCU3-Kanäle",
            colSelect: "Auswahl",
            colChannel: "Kanal",
            colType: "HSS-Typ",
            colKind: "HomeKit-Typ",
            colDim: "Dimmbar",
            kindContact: "Kontakt",
            kindCover: "Rollladen",
            kindLight: "Licht",
            kindOutlet: "Steckdose",
            dimLabel: "Dimmer",
            badgeRfWrite: "Funk-Aktor",
            badgeReadOnly: "Nur lesen",
            badgeSavedOnly: "Gespeichert (fehlt in ReGa)",
            loadingDevices: "Lade Kanäle...",
            noDevicesMatch: "Keine Kanäle entsprechen dem aktuellen Filter.",
            noDevicesFound: "Keine Kanäle gefunden.",
            notInstalledTitle: "sentinella-hap ist nicht installiert",
            notInstalledText: "Installiere das optionale Binary sentinella-hap unter /usr/local/addons/sentinella/bin/sentinella-hap (sowie /usr/local/etc/config/rc.d/sentinella-hap), um die Apple HomeKit-Bridge zu aktivieren.",
            regaUnavailableTitle: "CCU3 ReGaHSS nicht erreichbar",
            regaUnavailableText: "Live-Kanäle konnten nicht von der CCU3 gelesen werden. Gespeicherte Whitelist-Einträge bleiben unten bearbeitbar.",
            lastErrorTitle: "Bridge-Fehler",
            apiErrorTitle: "HomeKit-Status konnte nicht geladen werden",
            msgSaving: "Speichere Kanal-Whitelist...",
            msgSavedReloaded: "{n} Kanäle gespeichert und Bridge neu geladen.",
            msgSavedStopped: "{n} Kanäle gespeichert. Bridge ist gestoppt — zum Übernehmen starten.",
            msgSaveError: "Speichern fehlgeschlagen: {err}",
            msgReloadOk: "Bridge neu geladen (SIGHUP).",
            msgReloadErr: "Neu laden fehlgeschlagen: {err}",
            msgStartOk: "Bridge gestartet.",
            msgStartErr: "Start fehlgeschlagen: {err}",
            msgStopOk: "Bridge gestoppt.",
            msgStopErr: "Stoppen fehlgeschlagen: {err}",
            msgResetOk: "Kopplung zurückgesetzt. Scanne den neuen QR-Code in Apple Home.",
            msgResetErr: "Zurücksetzen fehlgeschlagen: {err}",
            msgWorking: "Bitte warten...",
            msgRefreshed: "Kanalliste aktualisiert.",
            msgRefreshErr: "Kanäle konnten nicht geladen werden: {err}"
        }
    };

    /* ----------------------------------------------------------------------
       State & Helpers
       ---------------------------------------------------------------------- */
    var state = {
        lang: "en",
        theme: "light",
        status: null,
        regaOk: true,
        devices: [],           // Merged device rows
        selection: {},         // address -> { address, name, kind, dimmable }
        filter: "all",
        query: "",
        dirty: false,
        busy: false,
        pairedExpanded: false,
        confirmOpen: false,
        feedback: null,        // { tone, text }
        loadError: null
    };

    function $(id) {
        return document.getElementById(id);
    }

    function t(key, vars) {
        var dict = I18N[state.lang] || I18N.en;
        var str = dict[key];
        if (typeof str !== "string") {
            str = I18N.en[key] || key;
        }
        if (vars) {
            var k;
            for (k in vars) {
                if (Object.prototype.hasOwnProperty.call(vars, k)) {
                    str = str.replace(new RegExp("\\{" + k + "\\}", "g"), String(vars[k]));
                }
            }
        }
        return str;
    }

    function maxAccessories() {
        var m = state.status && Number(state.status.max_accessories);
        return m > 0 ? m : MAX_ACCESSORIES_DEFAULT;
    }

    function normalizeKind(kind) {
        var k = String(kind || "contact").toLowerCase();
        return VALID_KINDS.indexOf(k) !== -1 ? k : "contact";
    }

    function isGarageDoorName(name) {
        var n = String(name || "").toLowerCase();
        return n.indexOf("tor garage") !== -1 || n.indexOf("garagentor") !== -1 || n.indexOf("garage door") !== -1;
    }

    function clearEl(el) {
        while (el.firstChild) {
            el.removeChild(el.firstChild);
        }
    }

    function selectedCount() {
        return Object.keys(state.selection).length;
    }

    function showFeedback(tone, text) {
        state.feedback = { tone: tone, text: text };
        renderFeedback();
    }

    function hideFeedback() {
        state.feedback = null;
        renderFeedback();
    }

    /* ----------------------------------------------------------------------
       Theme & Language Persistence
       ---------------------------------------------------------------------- */
    function loadPreferences() {
        try {
            var savedTheme = window.localStorage.getItem(THEME_KEY);
            if (savedTheme === "dark" || savedTheme === "light") {
                state.theme = savedTheme;
            }
        } catch (err) {}

        try {
            var savedLang = window.localStorage.getItem(LANG_KEY);
            if (savedLang !== "de" && savedLang !== "en") {
                savedLang = window.localStorage.getItem(LEGACY_LANG_KEY);
            }
            if (savedLang === "de" || savedLang === "en") {
                state.lang = savedLang;
            }
        } catch (err) {}
    }

    function applyTheme(theme) {
        state.theme = theme === "dark" ? "dark" : "light";
        document.documentElement.setAttribute("data-theme", state.theme);
        var meta = document.querySelector('meta[name="theme-color"]');
        if (meta) {
            meta.setAttribute("content", state.theme === "dark" ? "#09090b" : "#f8f8f9");
        }
        var scheme = document.querySelector('meta[name="color-scheme"]');
        if (scheme) {
            scheme.setAttribute("content", state.theme);
        }
        var buttons = document.querySelectorAll("#theme-toggle .theme-option");
        for (var i = 0; i < buttons.length; i++) {
            buttons[i].setAttribute(
                "aria-pressed",
                buttons[i].getAttribute("data-theme-value") === state.theme ? "true" : "false"
            );
        }
        try {
            window.localStorage.setItem(THEME_KEY, state.theme);
        } catch (err) {}
    }

    function applyLanguage(lang) {
        state.lang = lang === "de" ? "de" : "en";
        document.documentElement.setAttribute("lang", state.lang);
        document.title = t("pageTitle");

        var nodes = document.querySelectorAll("[data-i18n]");
        var i, key;
        for (i = 0; i < nodes.length; i++) {
            key = nodes[i].getAttribute("data-i18n");
            if (key) {
                nodes[i].textContent = t(key);
            }
        }

        var placeholders = document.querySelectorAll("[data-i18n-placeholder]");
        for (i = 0; i < placeholders.length; i++) {
            key = placeholders[i].getAttribute("data-i18n-placeholder");
            if (key) {
                placeholders[i].setAttribute("placeholder", t(key));
            }
        }

        var arias = document.querySelectorAll("[data-i18n-aria]");
        for (i = 0; i < arias.length; i++) {
            key = arias[i].getAttribute("data-i18n-aria");
            if (key) {
                arias[i].setAttribute("aria-label", t(key));
            }
        }

        var titles = document.querySelectorAll("[data-i18n-title]");
        for (i = 0; i < titles.length; i++) {
            key = titles[i].getAttribute("data-i18n-title");
            if (key) {
                titles[i].setAttribute("title", t(key));
            }
        }

        var langButtons = document.querySelectorAll("#lang-toggle .lang-option");
        for (i = 0; i < langButtons.length; i++) {
            langButtons[i].setAttribute(
                "aria-pressed",
                langButtons[i].getAttribute("data-lang") === state.lang ? "true" : "false"
            );
        }

        try {
            window.localStorage.setItem(LANG_KEY, state.lang);
        } catch (err) {}

        renderAll();
    }

    /* ----------------------------------------------------------------------
       API Client
       ---------------------------------------------------------------------- */
    function apiGet(url) {
        return fetch(url, {
            method: "GET",
            cache: "no-store",
            headers: { "Accept": "application/json" }
        }).then(function (res) {
            return res.text().then(function (raw) {
                var data = null;
                try {
                    data = raw ? JSON.parse(raw) : null;
                } catch (err) {
                    data = null;
                }
                if (!res.ok) {
                    throw new Error((data && data.error) || ("HTTP " + res.status));
                }
                if (!data || typeof data !== "object") {
                    throw new Error("Invalid JSON response");
                }
                return data;
            });
        });
    }

    function apiPost(payload) {
        return fetch(API_URL, {
            method: "POST",
            cache: "no-store",
            headers: {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest"
            },
            body: JSON.stringify(payload)
        }).then(function (res) {
            return res.text().then(function (raw) {
                var data = null;
                try {
                    data = raw ? JSON.parse(raw) : null;
                } catch (err) {
                    data = null;
                }
                if (!res.ok || (data && data.ok === false)) {
                    throw new Error((data && data.error) || ("HTTP " + res.status));
                }
                return data || { ok: true };
            });
        });
    }

    function buildSelectionFromStatus(status) {
        var map = {};
        var channels = status && Array.isArray(status.channels) ? status.channels : [];
        var i, ch, addr;
        for (i = 0; i < channels.length; i++) {
            ch = channels[i];
            if (!ch || !ch.address) continue;
            addr = String(ch.address);
            map[addr] = {
                address: addr,
                name: String(ch.name || addr),
                kind: normalizeKind(ch.kind),
                dimmable: Boolean(ch.dimmable)
            };
        }
        return map;
    }

    function mergeDevices(apiDevices, selectionMap) {
        var seen = {};
        var list = [];
        var i, dev, addr, saved, kind;

        if (Array.isArray(apiDevices)) {
            for (i = 0; i < apiDevices.length; i++) {
                dev = apiDevices[i];
                if (!dev || !dev.address) continue;
                addr = String(dev.address);
                if (seen[addr]) continue;
                seen[addr] = true;
                saved = selectionMap[addr] || null;
                kind = saved ? saved.kind : normalizeKind(dev.suggested_kind);
                if (!saved && isGarageDoorName(dev.name)) {
                    kind = "contact";
                }
                list.push({
                    address: addr,
                    name: String(dev.name || addr),
                    iface: String(dev.interface || ""),
                    hssType: String(dev.hss_type || ""),
                    datapoint: String(dev.datapoint || ""),
                    suggestedKind: normalizeKind(dev.suggested_kind),
                    kind: kind,
                    dimmable: saved ? saved.dimmable : Boolean(dev.dimmable),
                    selected: Boolean(saved),
                    missingInRega: false
                });
            }
        }

        // Always keep saved whitelist channels visible even if ReGaHSS is down or channel removed.
        var savedKeys = Object.keys(selectionMap);
        for (i = 0; i < savedKeys.length; i++) {
            addr = savedKeys[i];
            if (seen[addr]) continue;
            saved = selectionMap[addr];
            list.push({
                address: addr,
                name: saved.name,
                iface: "",
                hssType: "",
                datapoint: "",
                suggestedKind: saved.kind,
                kind: saved.kind,
                dimmable: saved.dimmable,
                selected: true,
                missingInRega: true
            });
        }

        list.sort(function (a, b) {
            if (a.selected !== b.selected) return a.selected ? -1 : 1;
            var na = a.name.toLowerCase();
            var nb = b.name.toLowerCase();
            if (na < nb) return -1;
            if (na > nb) return 1;
            return a.address < b.address ? -1 : (a.address > b.address ? 1 : 0);
        });

        return list;
    }

    function loadAll() {
        document.body.setAttribute("data-state", "loading");
        state.loadError = null;
        return apiGet(API_URL).then(function (status) {
            state.status = status;
            state.selection = buildSelectionFromStatus(status);
            state.dirty = false;
            return loadDevices(false);
        }).catch(function (err) {
            state.loadError = err && err.message ? err.message : "Network error";
            renderAll();
        }).then(function () {
            document.body.setAttribute("data-state", "ready");
        });
    }

    function loadDevices(showToast) {
        return apiGet(API_URL + "?action=devices").then(function (res) {
            state.regaOk = res.rega_ok !== false;
            state.devices = mergeDevices(res.devices || [], state.selection);
            if (showToast) {
                showFeedback("success", t("msgRefreshed"));
            }
            renderAll();
        }).catch(function (err) {
            state.regaOk = false;
            state.devices = mergeDevices([], state.selection);
            if (showToast) {
                showFeedback("error", t("msgRefreshErr", { err: err.message || "error" }));
            }
            renderAll();
        });
    }

    function refreshStatusOnly() {
        return apiGet(API_URL).then(function (status) {
            state.status = status;
            renderAll();
        });
    }

    /* ----------------------------------------------------------------------
       Rendering
       ---------------------------------------------------------------------- */
    function renderFeedback() {
        var box = $("hk-feedback");
        var text = $("hk-feedback-text");
        if (!state.feedback) {
            box.hidden = true;
            return;
        }
        box.setAttribute("data-tone", state.feedback.tone);
        text.textContent = state.feedback.text;
        box.hidden = false;
    }

    function renderNotice() {
        var notice = $("hk-notice");
        var title = $("hk-notice-title");
        var text = $("hk-notice-text");
        var retry = $("hk-notice-retry");

        retry.hidden = true;

        if (state.loadError) {
            notice.setAttribute("data-tone", "error");
            title.textContent = t("apiErrorTitle");
            text.textContent = state.loadError;
            retry.hidden = false;
            notice.hidden = false;
            return;
        }

        if (state.status && state.status.installed === false) {
            notice.setAttribute("data-tone", "warning");
            title.textContent = t("notInstalledTitle");
            text.textContent = t("notInstalledText");
            notice.hidden = false;
            return;
        }

        if (state.status && state.status.last_error) {
            notice.setAttribute("data-tone", "error");
            title.textContent = t("lastErrorTitle");
            text.textContent = String(state.status.last_error);
            notice.hidden = false;
            return;
        }

        if (!state.regaOk) {
            notice.setAttribute("data-tone", "warning");
            title.textContent = t("regaUnavailableTitle");
            text.textContent = t("regaUnavailableText");
            notice.hidden = false;
            return;
        }

        notice.hidden = true;
    }

    function renderStatus() {
        var st = state.status;
        var card = $("hk-status-card");
        var badge = $("hk-state-badge");
        var exportedEl = $("hk-exported");
        var exportedCap = $("hk-exported-cap");
        var cfgEl = $("hk-config-num");
        var portEl = $("hk-port");
        var nameEl = $("hk-bridge-name");
        var pairingsEl = $("hk-pairings");

        var max = maxAccessories();
        exportedCap.textContent = "/ " + max;

        if (!st) {
            card.setAttribute("data-bridge-state", "STOPPED");
            badge.setAttribute("data-bridge-state", "STOPPED");
            badge.textContent = "\u2014";
            exportedEl.textContent = "0";
            cfgEl.textContent = "\u2014";
            portEl.textContent = "\u2014";
            nameEl.textContent = "\u2014";
            pairingsEl.textContent = "\u2014";
            return;
        }

        var bridgeState;
        var badgeText;
        if (st.installed === false) {
            bridgeState = "NOT_INSTALLED";
            badgeText = t("stateNotInstalled");
        } else {
            bridgeState = String(st.state || (st.running ? (st.paired ? "PAIRED" : "READY") : "STOPPED")).toUpperCase();
            if (bridgeState === "PAIRED") badgeText = t("statePaired");
            else if (bridgeState === "READY") badgeText = t("stateReady");
            else {
                bridgeState = "STOPPED";
                badgeText = t("stateStopped");
            }
        }

        card.setAttribute("data-bridge-state", bridgeState);
        badge.setAttribute("data-bridge-state", bridgeState);
        badge.textContent = badgeText;

        var exp = typeof st.exported === "number" ? st.exported : selectedCount();
        exportedEl.textContent = String(exp);
        cfgEl.textContent = st.configuration_number != null ? String(st.configuration_number) : "\u2014";
        portEl.textContent = st.port != null ? String(st.port) : "\u2014";
        nameEl.textContent = st.bridge_name ? String(st.bridge_name) : "\u2014";
        pairingsEl.textContent = st.pairings_count != null ? String(st.pairings_count) : "0";
    }

    function renderPairing() {
        var st = state.status;
        var panel = $("hk-pairing-panel");
        var pill = $("hk-paired-pill");
        var note = $("hk-paired-note");
        var toggle = $("hk-pairing-toggle");
        var toggleLabel = $("hk-pairing-toggle-label");
        var toggleMark = $("hk-pairing-toggle-mark");
        var body = $("hk-pairing-body");
        var qrContainer = $("hk-qr-container");
        var codeEl = $("hk-setup-code");
        var metaEl = $("hk-setup-meta");

        var paired = Boolean(st && st.paired);
        panel.setAttribute("data-paired", paired ? "true" : "false");
        pill.hidden = !paired;
        note.hidden = !paired;

        if (paired) {
            toggle.hidden = false;
            toggle.setAttribute("aria-expanded", state.pairedExpanded ? "true" : "false");
            toggleLabel.textContent = state.pairedExpanded ? t("hideSetupCode") : t("showSetupCode");
            toggleMark.textContent = state.pairedExpanded ? "\u2212" : "+";
            body.hidden = !state.pairedExpanded;
        } else {
            toggle.hidden = true;
            body.hidden = false;
        }

        var setupCode = st && st.setup_code ? String(st.setup_code) : "";
        var setupUri = st && st.setup_uri ? String(st.setup_uri) : "";
        var setupId = st && st.setup_id ? String(st.setup_id) : "";

        codeEl.textContent = setupCode || "\u2014";

        var metaParts = [];
        if (setupId) metaParts.push("ID: " + setupId);
        if (setupUri) metaParts.push(setupUri);
        metaEl.textContent = metaParts.join(" \u00b7 ");

        clearEl(qrContainer);
        if (!setupUri) {
            var empty = document.createElement("span");
            empty.className = "hk-qr-empty";
            empty.textContent = t("noQr");
            qrContainer.appendChild(empty);
            return;
        }

        try {
            var svg = QR.toSvgElement(setupUri, 4);
            qrContainer.appendChild(svg);
        } catch (err) {
            var errSpan = document.createElement("span");
            errSpan.className = "hk-qr-empty";
            errSpan.textContent = t("qrError");
            qrContainer.appendChild(errSpan);
        }
    }

    function renderControls() {
        var st = state.status;
        var installed = Boolean(st && st.installed !== false);
        var running = Boolean(st && st.running);

        var btnReload = $("hk-btn-reload");
        var btnToggle = $("hk-btn-toggle-run");
        var btnReset = $("hk-btn-reset");
        var confirmBox = $("hk-reset-confirm");

        btnToggle.textContent = running ? t("btnStop") : t("btnStart");
        btnToggle.className = running ? "button button-outline" : "button button-primary";

        btnReload.disabled = state.busy || !installed || !running;
        btnToggle.disabled = state.busy || !installed;
        btnReset.disabled = state.busy || !installed;

        $("hk-confirm-yes").disabled = state.busy;
        $("hk-confirm-cancel").disabled = state.busy;
        confirmBox.hidden = !state.confirmOpen;
    }

    function filteredDevices() {
        var q = state.query.trim().toLowerCase();
        var f = state.filter;
        var out = [];
        var i, dev, matchesFilter, hay;
        for (i = 0; i < state.devices.length; i++) {
            dev = state.devices[i];
            if (f === "all") matchesFilter = true;
            else if (f === "selected") matchesFilter = dev.selected;
            else matchesFilter = dev.kind === f;

            if (!matchesFilter) continue;

            if (q) {
                hay = (dev.name + " " + dev.address + " " + dev.hssType + " " + dev.iface + " " + dev.kind).toLowerCase();
                if (hay.indexOf(q) === -1) continue;
            }
            out.push(dev);
        }
        return out;
    }

    function countByFilter() {
        var counts = { all: state.devices.length, selected: 0, contact: 0, cover: 0, light: 0, outlet: 0 };
        var i, dev;
        for (i = 0; i < state.devices.length; i++) {
            dev = state.devices[i];
            if (dev.selected) counts.selected++;
            if (Object.prototype.hasOwnProperty.call(counts, dev.kind)) {
                counts[dev.kind]++;
            }
        }
        return counts;
    }

    function renderFilters() {
        var wrap = $("hk-filters");
        clearEl(wrap);
        var counts = countByFilter();
        var defs = [
            { id: "all", label: t("filterAll") },
            { id: "selected", label: t("filterSelected") },
            { id: "contact", label: t("filterContact") },
            { id: "cover", label: t("filterCover") },
            { id: "light", label: t("filterLight") },
            { id: "outlet", label: t("filterOutlet") }
        ];
        var i, def, btn, cSpan;
        for (i = 0; i < defs.length; i++) {
            def = defs[i];
            btn = document.createElement("button");
            btn.type = "button";
            btn.className = "hk-pill";
            btn.setAttribute("data-filter", def.id);
            btn.setAttribute("aria-pressed", state.filter === def.id ? "true" : "false");
            btn.textContent = def.label;
            cSpan = document.createElement("span");
            cSpan.className = "hk-pill-count";
            cSpan.textContent = String(counts[def.id] || 0);
            btn.appendChild(cSpan);
            btn.addEventListener("click", onFilterClick);
            wrap.appendChild(btn);
        }
    }

    function renderCounterAndToolbar() {
        var sel = selectedCount();
        var max = maxAccessories();
        var counter = $("hk-selected-counter");
        counter.textContent = sel + " / " + max;
        if (sel >= max) counter.setAttribute("data-limit", "full");
        else if (sel >= max - 10) counter.setAttribute("data-limit", "near");
        else counter.removeAttribute("data-limit");

        $("hk-limit-warning").hidden = sel < max;
        $("hk-limit-warning").textContent = t("limitReached", { max: max });
        $("hk-dirty-badge").hidden = !state.dirty;

        $("hk-btn-save").disabled = state.busy;
        $("hk-btn-refresh").disabled = state.busy;
    }

    function renderChannels() {
        var tbody = $("hk-channels-body");
        clearEl(tbody);

        var rows = filteredDevices();
        var sel = selectedCount();
        var max = maxAccessories();

        if (rows.length === 0) {
            var emptyTr = document.createElement("tr");
            emptyTr.className = "hk-empty-row";
            var emptyTd = document.createElement("td");
            emptyTd.setAttribute("colspan", "5");
            emptyTd.textContent = state.devices.length === 0 ? t("noDevicesFound") : t("noDevicesMatch");
            emptyTr.appendChild(emptyTd);
            tbody.appendChild(emptyTr);
            return;
        }

        var kindLabels = {
            contact: t("kindContact"),
            cover: t("kindCover"),
            light: t("kindLight"),
            outlet: t("kindOutlet")
        };

        var i, dev, tr, tdCheck, cb, tdName, nameDiv, subDiv, addrSpan, tag, tdType, typeTag, tdMap, selectEl, k, opt, tdDim, dimWrap, dimCb, dimLbl, dash;
        for (i = 0; i < rows.length; i++) {
            dev = rows[i];
            tr = document.createElement("tr");
            tr.setAttribute("data-selected", dev.selected ? "true" : "false");

            // Checkbox column
            tdCheck = document.createElement("td");
            tdCheck.className = "hk-col-check";
            cb = document.createElement("input");
            cb.type = "checkbox";
            cb.className = "hk-checkbox";
            cb.checked = dev.selected;
            cb.disabled = !dev.selected && sel >= max;
            cb.setAttribute("data-address", dev.address);
            cb.setAttribute("aria-label", dev.name);
            cb.addEventListener("change", onChannelToggle);
            tdCheck.appendChild(cb);
            tr.appendChild(tdCheck);

            // Name & address column (strictly textContent)
            tdName = document.createElement("td");
            tdName.className = "hk-col-name";
            nameDiv = document.createElement("div");
            nameDiv.className = "hk-ch-name";
            nameDiv.textContent = dev.name;
            tdName.appendChild(nameDiv);

            subDiv = document.createElement("div");
            subDiv.className = "hk-ch-sub";
            addrSpan = document.createElement("span");
            addrSpan.className = "hk-ch-address";
            addrSpan.textContent = dev.address;
            subDiv.appendChild(addrSpan);

            if (dev.missingInRega) {
                tag = document.createElement("span");
                tag.className = "hk-tag hk-tag-missing";
                tag.textContent = t("badgeSavedOnly");
                subDiv.appendChild(tag);
            } else if (dev.kind === "contact") {
                tag = document.createElement("span");
                tag.className = "hk-tag hk-tag-ro";
                tag.textContent = t("badgeReadOnly");
                subDiv.appendChild(tag);
            } else {
                tag = document.createElement("span");
                tag.className = "hk-tag hk-tag-rf";
                tag.textContent = t("badgeRfWrite");
                subDiv.appendChild(tag);
            }
            tdName.appendChild(subDiv);
            tr.appendChild(tdName);

            // HSS type tag column
            tdType = document.createElement("td");
            tdType.className = "hk-col-type";
            typeTag = document.createElement("span");
            typeTag.className = "hk-tag";
            typeTag.textContent = dev.hssType || dev.iface || "\u2014";
            tdType.appendChild(typeTag);
            tr.appendChild(tdType);

            // HomeKit kind select column
            tdMap = document.createElement("td");
            tdMap.className = "hk-col-mapping";
            selectEl = document.createElement("select");
            selectEl.className = "hk-kind-select";
            selectEl.setAttribute("data-address", dev.address);
            selectEl.setAttribute("aria-label", t("colKind") + ": " + dev.name);
            for (k = 0; k < VALID_KINDS.length; k++) {
                opt = document.createElement("option");
                opt.value = VALID_KINDS[k];
                opt.textContent = kindLabels[VALID_KINDS[k]];
                if (dev.kind === VALID_KINDS[k]) {
                    opt.selected = true;
                }
                selectEl.appendChild(opt);
            }
            selectEl.addEventListener("change", onKindChange);
            tdMap.appendChild(selectEl);
            tr.appendChild(tdMap);

            // Dimmable column (only for light)
            tdDim = document.createElement("td");
            tdDim.className = "hk-col-dim";
            if (dev.kind === "light") {
                dimWrap = document.createElement("label");
                dimWrap.className = "hk-dim-wrap";
                dimCb = document.createElement("input");
                dimCb.type = "checkbox";
                dimCb.className = "hk-checkbox";
                dimCb.checked = Boolean(dev.dimmable);
                dimCb.setAttribute("data-address", dev.address);
                dimCb.addEventListener("change", onDimmableChange);
                dimLbl = document.createElement("span");
                dimLbl.textContent = t("dimLabel");
                dimWrap.appendChild(dimCb);
                dimWrap.appendChild(dimLbl);
                tdDim.appendChild(dimWrap);
            } else {
                dash = document.createElement("span");
                dash.className = "hk-dim-dash";
                dash.textContent = "\u2014";
                tdDim.appendChild(dash);
            }
            tr.appendChild(tdDim);

            tbody.appendChild(tr);
        }
    }

    function renderAll() {
        renderNotice();
        renderFeedback();
        renderStatus();
        renderPairing();
        renderControls();
        renderFilters();
        renderCounterAndToolbar();
        renderChannels();
    }

    /* ----------------------------------------------------------------------
       Event Handlers
       ---------------------------------------------------------------------- */
    function findDevice(addr) {
        var i;
        for (i = 0; i < state.devices.length; i++) {
            if (state.devices[i].address === addr) return state.devices[i];
        }
        return null;
    }

    function syncSelectionEntry(dev) {
        if (dev.selected) {
            state.selection[dev.address] = {
                address: dev.address,
                name: dev.name,
                kind: dev.kind,
                dimmable: dev.kind === "light" ? Boolean(dev.dimmable) : false
            };
        } else {
            delete state.selection[dev.address];
        }
    }

    function onFilterClick(ev) {
        state.filter = ev.currentTarget.getAttribute("data-filter") || "all";
        renderFilters();
        renderChannels();
    }

    function onChannelToggle(ev) {
        var addr = ev.currentTarget.getAttribute("data-address");
        var dev = findDevice(addr);
        if (!dev) return;
        if (ev.currentTarget.checked && !dev.selected && selectedCount() >= maxAccessories()) {
            ev.currentTarget.checked = false;
            return;
        }
        dev.selected = ev.currentTarget.checked;
        syncSelectionEntry(dev);
        state.dirty = true;
        renderFilters();
        renderCounterAndToolbar();
        renderChannels();
    }

    function onKindChange(ev) {
        var addr = ev.currentTarget.getAttribute("data-address");
        var dev = findDevice(addr);
        if (!dev) return;
        dev.kind = normalizeKind(ev.currentTarget.value);
        if (dev.kind !== "light") {
            dev.dimmable = false;
        }
        if (dev.selected) {
            syncSelectionEntry(dev);
            state.dirty = true;
        }
        renderFilters();
        renderCounterAndToolbar();
        renderChannels();
    }

    function onDimmableChange(ev) {
        var addr = ev.currentTarget.getAttribute("data-address");
        var dev = findDevice(addr);
        if (!dev) return;
        dev.dimmable = Boolean(ev.currentTarget.checked);
        if (dev.selected) {
            syncSelectionEntry(dev);
            state.dirty = true;
        }
        renderCounterAndToolbar();
    }

    function onSaveAndReload() {
        if (state.busy) return;
        var keys = Object.keys(state.selection);
        var channels = [];
        var i, entry;
        for (i = 0; i < keys.length; i++) {
            entry = state.selection[keys[i]];
            channels.push({
                address: entry.address,
                name: entry.name,
                kind: entry.kind,
                dimmable: entry.kind === "light" ? Boolean(entry.dimmable) : false
            });
        }

        state.busy = true;
        showFeedback("pending", t("msgSaving"));
        renderControls();
        renderCounterAndToolbar();

        apiPost({ action: "save_whitelist", channels: channels }).then(function () {
            state.dirty = false;
            if (state.status && state.status.installed !== false && state.status.running) {
                return apiPost({ action: "reload" }).then(function () {
                    return refreshStatusOnly().then(function () {
                        showFeedback("success", t("msgSavedReloaded", { n: channels.length }));
                    });
                });
            }
            return refreshStatusOnly().then(function () {
                showFeedback("success", t("msgSavedStopped", { n: channels.length }));
            });
        }).catch(function (err) {
            showFeedback("error", t("msgSaveError", { err: err.message || "error" }));
        }).then(function () {
            state.busy = false;
            renderControls();
            renderCounterAndToolbar();
        });
    }

    function runBridgeAction(action, okKey, errKey) {
        if (state.busy) return;
        state.busy = true;
        state.confirmOpen = false;
        showFeedback("pending", t("msgWorking"));
        renderControls();

        apiPost({ action: action }).then(function () {
            return refreshStatusOnly().then(function () {
                if (action === "reset_pairing") {
                    state.pairedExpanded = false;
                }
                showFeedback("success", t(okKey));
            });
        }).catch(function (err) {
            showFeedback("error", t(errKey, { err: err.message || "error" }));
        }).then(function () {
            state.busy = false;
            renderAll();
        });
    }

    function bindEvents() {
        var langButtons = document.querySelectorAll("#lang-toggle .lang-option");
        var i;
        for (i = 0; i < langButtons.length; i++) {
            langButtons[i].addEventListener("click", function (ev) {
                applyLanguage(ev.currentTarget.getAttribute("data-lang"));
            });
        }

        var themeButtons = document.querySelectorAll("#theme-toggle .theme-option");
        for (i = 0; i < themeButtons.length; i++) {
            themeButtons[i].addEventListener("click", function (ev) {
                applyTheme(ev.currentTarget.getAttribute("data-theme-value"));
            });
        }

        $("hk-feedback-close").addEventListener("click", hideFeedback);
        $("hk-notice-retry").addEventListener("click", loadAll);

        $("hk-pairing-toggle").addEventListener("click", function () {
            state.pairedExpanded = !state.pairedExpanded;
            renderPairing();
        });

        $("hk-btn-reload").addEventListener("click", function () {
            runBridgeAction("reload", "msgReloadOk", "msgReloadErr");
        });

        $("hk-btn-toggle-run").addEventListener("click", function () {
            var running = Boolean(state.status && state.status.running);
            if (running) {
                runBridgeAction("stop", "msgStopOk", "msgStopErr");
            } else {
                runBridgeAction("start", "msgStartOk", "msgStartErr");
            }
        });

        $("hk-btn-reset").addEventListener("click", function () {
            state.confirmOpen = true;
            renderControls();
        });

        $("hk-confirm-cancel").addEventListener("click", function () {
            state.confirmOpen = false;
            renderControls();
        });

        $("hk-confirm-yes").addEventListener("click", function () {
            runBridgeAction("reset_pairing", "msgResetOk", "msgResetErr");
        });

        $("hk-search").addEventListener("input", function (ev) {
            state.query = ev.target.value || "";
            renderChannels();
        });

        $("hk-btn-refresh").addEventListener("click", function () {
            if (state.busy) return;
            state.busy = true;
            renderCounterAndToolbar();
            loadDevices(true).then(function () {
                state.busy = false;
                renderCounterAndToolbar();
            });
        });

        $("hk-btn-save").addEventListener("click", onSaveAndReload);

        window.addEventListener("beforeunload", function (ev) {
            if (state.dirty) {
                ev.preventDefault();
                ev.returnValue = "";
            }
        });
    }

    function init() {
        loadPreferences();
        applyTheme(state.theme);
        applyLanguage(state.lang);
        bindEvents();
        loadAll();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }
})();
