import { describe, expect, it } from 'vitest';

import { findVisibleNodePosition, nodeSize } from './nodePlacement';

describe('findVisibleNodePosition', () => {
  it('scans additional visible columns instead of overlapping when one side is full', () => {
    const occupied = [
      { position: { x: 680, y: 100 } },
      { position: { x: 680, y: 314 } },
      { position: { x: 336, y: 100 } },
    ];

    const position = findVisibleNodePosition(
      occupied, { x: 20, y: 100 }, { x: 1000, y: 620 }, 'right',
      { width: 320, height: 190 });

    expect(position.x).toBeGreaterThanOrEqual(20);
    expect(position.x + 320).toBeLessThanOrEqual(1000);
    expect(position.y).toBeGreaterThanOrEqual(100);
    expect(position.y + 190).toBeLessThanOrEqual(620);
    for (const node of occupied) {
      const overlaps = position.x < node.position.x + 320 &&
        position.x + 320 > node.position.x &&
        position.y < node.position.y + 190 &&
        position.y + 190 > node.position.y;
      expect(overlaps).toBe(false);
    }
  });

  it('uses measured card sizes and never falls below the usable viewport', () => {
    const occupied = [
      { type: 'asset' as const, position: { x: 360, y: 180 },
        measured: { width: 220, height: 230 } },
      { type: 'video_generation' as const, position: { x: 300, y: 440 },
        measured: { width: 208, height: 190 } },
    ];
    const size = nodeSize('comfyui');

    const position = findVisibleNodePosition(
      occupied, { x: 20, y: 180 }, { x: 760, y: 650 }, 'right', size);

    expect(position.x).toBeGreaterThanOrEqual(20);
    expect(position.x + size.width).toBeLessThanOrEqual(760);
    expect(position.y).toBeGreaterThanOrEqual(180);
    expect(position.y + size.height).toBeLessThanOrEqual(650);
  });

  it('extends the canvas instead of covering a node when the viewport is full', () => {
    const size = { width: 208, height: 150 };
    const occupied = [
      { position: { x: 0, y: 0 }, measured: { width: 500, height: 500 } },
    ];

    const position = findVisibleNodePosition(
      occupied, { x: 0, y: 0 }, { x: 400, y: 400 }, 'right', size);

    expect(position.x).toBeGreaterThan(400 - size.width);
  });
});
