/**
 * Zero-dependency ISO/IEC 18004 QR Code Generator (Byte Mode, EC Level M, Versions 1-6).
 *
 * Used by the Parent Dashboard to display a scannable SVG QR code for the
 * home Wi-Fi URL (e.g. `http://192.168.1.78:8080`) so iPhones and iPads can
 * connect immediately with the camera app—no external CDN required.
 */
(() => {
  "use strict";

  // Version 1..6 parameters for Error Correction Level M (ISO/IEC 18004 Table 9).
  // [version, size, totalDataBytes, blocks, ecBytesPerBlock, alignmentCenters]
  const VERSIONS_M = [
    { ver: 1, size: 21, dataBytes: 16, blocks: 1, ecPerBlock: 10, align: [] },
    { ver: 2, size: 25, dataBytes: 28, blocks: 1, ecPerBlock: 16, align: [6, 18] },
    { ver: 3, size: 29, dataBytes: 44, blocks: 1, ecPerBlock: 26, align: [6, 22] },
    { ver: 4, size: 33, dataBytes: 64, blocks: 2, ecPerBlock: 18, align: [6, 26] },
    { ver: 5, size: 37, dataBytes: 86, blocks: 2, ecPerBlock: 24, align: [6, 30] },
    { ver: 6, size: 41, dataBytes: 108, blocks: 4, ecPerBlock: 16, align: [6, 34] },
  ];

  // Precomputed GF(256) exp/log tables using QR primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11D).
  const GF_EXP = new Uint8Array(512);
  const GF_LOG = new Uint8Array(256);
  (() => {
    let x = 1;
    for (let i = 0; i < 255; i++) {
      GF_EXP[i] = x;
      GF_LOG[x] = i;
      x <<= 1;
      if (x & 0x100) x ^= 0x11d;
    }
    for (let i = 255; i < 512; i++) {
      GF_EXP[i] = GF_EXP[i - 255];
    }
  })();

  function gfMul(a, b) {
    if (a === 0 || b === 0) return 0;
    return GF_EXP[GF_LOG[a] + GF_LOG[b]];
  }

  /** Build Reed-Solomon generator polynomial of degree `degree`. */
  function rsGeneratorPoly(degree) {
    let poly = [1];
    for (let i = 0; i < degree; i++) {
      const next = new Array(poly.length + 1).fill(0);
      const factor = GF_EXP[i];
      for (let j = 0; j < poly.length; j++) {
        next[j] ^= poly[j];
        next[j + 1] ^= gfMul(poly[j], factor);
      }
      poly = next;
    }
    return poly;
  }

  /** Compute `ecLen` Reed-Solomon error-correction bytes for `dataBytes`. */
  function rsRemainder(dataBytes, ecLen) {
    const gen = rsGeneratorPoly(ecLen);
    const rem = new Uint8Array(ecLen);
    for (let i = 0; i < dataBytes.length; i++) {
      const factor = dataBytes[i] ^ rem[0];
      rem.copyWithin(0, 1);
      rem[ecLen - 1] = 0;
      if (factor !== 0) {
        for (let j = 0; j < ecLen; j++) {
          rem[j] ^= gfMul(gen[j + 1], factor);
        }
      }
    }
    return rem;
  }

  /** Encode a UTF-8 string into QR Byte-mode data codewords + interleaved EC codewords. */
  function encodeCodewords(text) {
    const bytes = new TextEncoder().encode(text);
    // Byte mode header for versions 1..9 uses 4-bit mode (0100) + 8-bit length = 12 bits (+4 terminator).
    const spec = VERSIONS_M.find((v) => bytes.length + 2 <= v.dataBytes);
    if (!spec) {
      throw new Error("URL too long for QR Versions 1-6");
    }

    // Build bit stream: mode (0100), byte count (8 bits), payload bytes, terminator, byte padding.
    const bits = [];
    const pushBits = (val, count) => {
      for (let i = count - 1; i >= 0; i--) bits.push((val >>> i) & 1);
    };
    pushBits(0b0100, 4);
    pushBits(bytes.length, 8);
    for (const b of bytes) pushBits(b, 8);

    const maxBits = spec.dataBytes * 8;
    const termLen = Math.min(4, maxBits - bits.length);
    pushBits(0, termLen);
    while (bits.length % 8 !== 0) bits.push(0);

    const data = [];
    for (let i = 0; i < bits.length; i += 8) {
      let byteVal = 0;
      for (let j = 0; j < 8; j++) byteVal = (byteVal << 1) | bits[i + j];
      data.push(byteVal);
    }

    // Pad with alternating 0xEC / 0x11 codewords up to capacity.
    const padBytes = [0xec, 0x11];
    let padIdx = 0;
    while (data.length < spec.dataBytes) {
      data.push(padBytes[padIdx % 2]);
      padIdx++;
    }

    // Split into equal blocks (all Versions 1-6 at EC Level M have equal block sizes).
    const blockDataLen = spec.dataBytes / spec.blocks;
    const dataBlocks = [];
    const ecBlocks = [];
    for (let b = 0; b < spec.blocks; b++) {
      const slice = data.slice(b * blockDataLen, (b + 1) * blockDataLen);
      dataBlocks.push(slice);
      ecBlocks.push(rsRemainder(slice, spec.ecPerBlock));
    }

    // Interleave data codewords, then EC codewords.
    const codewords = [];
    for (let i = 0; i < blockDataLen; i++) {
      for (let b = 0; b < spec.blocks; b++) codewords.push(dataBlocks[b][i]);
    }
    for (let i = 0; i < spec.ecPerBlock; i++) {
      for (let b = 0; b < spec.blocks; b++) codewords.push(ecBlocks[b][i]);
    }
    return { spec, codewords };
  }

  /** Compute the 15-bit BCH format string for EC Level M (00) + mask pattern (0..7). */
  function formatBitsM(mask) {
    const data = (0b00 << 3) | mask; // EC Level M = 00
    let rem = data << 10;
    const poly = 0x537;
    for (let i = 14; i >= 10; i--) {
      if (rem & (1 << i)) rem ^= poly << (i - 10);
    }
    return ((data << 10) | rem) ^ 0x5412;
  }

  function maskCondition(mask, r, c) {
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

  /** Build the QR module grid (2D boolean array) with optimal mask pattern selected. */
  function buildMatrix(text) {
    const { spec, codewords } = encodeCodewords(text);
    const n = spec.size;
    const modules = Array.from({ length: n }, () => new Uint8Array(n));
    const isFunc = Array.from({ length: n }, () => new Uint8Array(n));

    const setFunc = (r, c, dark) => {
      if (r >= 0 && r < n && c >= 0 && c < n) {
        modules[r][c] = dark ? 1 : 0;
        isFunc[r][c] = 1;
      }
    };

    // Draw 7x7 finder patterns + 1-module white separator at 3 corners.
    const drawFinder = (tr, tc) => {
      for (let dr = -1; dr <= 7; dr++) {
        for (let dc = -1; dc <= 7; dc++) {
          const r = tr + dr;
          const c = tc + dc;
          if (r < 0 || r >= n || c < 0 || c >= n) continue;
          const dist = Math.max(Math.abs(dr - 3), Math.abs(dc - 3));
          const dark = dist !== 2 && dist !== 4;
          setFunc(r, c, dark);
        }
      }
    };
    drawFinder(0, 0);
    drawFinder(0, n - 7);
    drawFinder(n - 7, 0);

    // Draw alternating timing patterns along row 6 and column 6.
    for (let i = 8; i < n - 8; i++) {
      setFunc(6, i, i % 2 === 0);
      setFunc(i, 6, i % 2 === 0);
    }

    // Draw 5x5 alignment patterns (skipping corners occupied by finder patterns).
    for (const ar of spec.align) {
      for (const ac of spec.align) {
        if (isFunc[ar][ac]) continue;
        for (let dr = -2; dr <= 2; dr++) {
          for (let dc = -2; dc <= 2; dc++) {
            const dist = Math.max(Math.abs(dr), Math.abs(dc));
            setFunc(ar + dr, ac + dc, dist !== 1);
          }
        }
      }
    }

    // Reserve format-information strips and mandatory dark module.
    for (let i = 0; i <= 8; i++) {
      if (i !== 6) {
        setFunc(8, i, false);
        setFunc(i, 8, false);
      }
    }
    for (let i = n - 8; i < n; i++) {
      setFunc(8, i, false);
      setFunc(i, 8, false);
    }
    setFunc(n - 8, 8, true); // Mandatory dark module

    // Place data + EC bits in standard bottom-right zigzag columns.
    const bitList = [];
    for (const cw of codewords) {
      for (let i = 7; i >= 0; i--) bitList.push((cw >>> i) & 1);
    }
    let bitIdx = 0;
    let upward = true;
    for (let right = n - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5; // Skip vertical timing column
      for (let vert = 0; vert < n; vert++) {
        const r = upward ? n - 1 - vert : vert;
        for (let j = 0; j < 2; j++) {
          const c = right - j;
          if (!isFunc[r][c]) {
            modules[r][c] = bitIdx < bitList.length ? bitList[bitIdx++] : 0;
          }
        }
      }
      upward = !upward;
    }

    const writeFormat = (grid, mask) => {
      const fmt = formatBitsM(mask);
      for (let i = 0; i <= 5; i++) grid[8][i] = (fmt >>> (14 - i)) & 1;
      grid[8][7] = (fmt >>> 8) & 1;
      grid[8][8] = (fmt >>> 7) & 1;
      grid[7][8] = (fmt >>> 6) & 1;
      for (let i = 9; i < 15; i++) grid[14 - i][8] = (fmt >>> (14 - i)) & 1;

      for (let i = 0; i < 8; i++) grid[8][n - 1 - i] = (fmt >>> i) & 1;
      for (let i = 8; i < 15; i++) grid[n - 15 + i][8] = (fmt >>> i) & 1;
      grid[n - 8][8] = 1;
    };

    // Simple penalty evaluation (runs + balance) to choose the cleanest mask pattern.
    const penalty = (grid) => {
      let score = 0;
      let darkCount = 0;
      for (let r = 0; r < n; r++) {
        let runColor = grid[r][0];
        let runLen = 1;
        darkCount += runColor;
        for (let c = 1; c < n; c++) {
          darkCount += grid[r][c];
          if (grid[r][c] === runColor) {
            runLen++;
            if (runLen === 5) score += 3;
            else if (runLen > 5) score += 1;
          } else {
            runColor = grid[r][c];
            runLen = 1;
          }
        }
      }
      for (let c = 0; c < n; c++) {
        let runColor = grid[0][c];
        let runLen = 1;
        for (let r = 1; r < n; r++) {
          if (grid[r][c] === runColor) {
            runLen++;
            if (runLen === 5) score += 3;
            else if (runLen > 5) score += 1;
          } else {
            runColor = grid[r][c];
            runLen = 1;
          }
        }
      }
      // 2x2 uniform blocks penalty
      for (let r = 0; r < n - 1; r++) {
        for (let c = 0; c < n - 1; c++) {
          const v = grid[r][c];
          if (v === grid[r][c + 1] && v === grid[r + 1][c] && v === grid[r + 1][c + 1]) {
            score += 3;
          }
        }
      }
      const ratio = Math.abs((darkCount * 100) / (n * n) - 50);
      score += Math.floor(ratio / 5) * 10;
      return score;
    };

    let bestGrid = null;
    let bestScore = Infinity;
    for (let mask = 0; mask < 8; mask++) {
      const cand = modules.map((row) => new Uint8Array(row));
      for (let r = 0; r < n; r++) {
        for (let c = 0; c < n; c++) {
          if (!isFunc[r][c] && maskCondition(mask, r, c)) {
            cand[r][c] ^= 1;
          }
        }
      }
      writeFormat(cand, mask);
      const s = penalty(cand);
      if (s < bestScore) {
        bestScore = s;
        bestGrid = cand;
      }
    }
    return bestGrid;
  }

  /** Render `text` as a crisp, self-contained SVG string with a 4-module white quiet zone. */
  function toSvg(text, pixelSize = 176) {
    const grid = buildMatrix(text);
    const n = grid.length;
    const quiet = 4;
    const total = n + quiet * 2;
    const paths = [];
    for (let r = 0; r < n; r++) {
      for (let c = 0; c < n; c++) {
        if (grid[r][c]) {
          paths.push(`M${c + quiet},${r + quiet}h1v1h-1z`);
        }
      }
    }
    return (
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${total} ${total}" ` +
      `width="${pixelSize}" height="${pixelSize}" shape-rendering="crispEdges" role="img" aria-label="QR code for home Wi-Fi URL">` +
      `<rect width="${total}" height="${total}" fill="#ffffff"/>` +
      `<path d="${paths.join("")}" fill="#0f0f0f"/>` +
      `</svg>`
    );
  }

  window.RhymeGuardQR = { toSvg, buildMatrix };
})();
