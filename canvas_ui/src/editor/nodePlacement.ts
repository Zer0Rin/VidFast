import type { NodeType, Point } from '../types';

const GAP = 24;
const SCAN_STEP = 24;

export interface NodeSize {
  width: number;
  height: number;
}

interface Positioned {
  position: Point;
  type?: NodeType | undefined;
  measured?: { width?: number | undefined; height?: number | undefined } | undefined;
}

const NODE_SIZES: Record<NodeType, NodeSize> = {
  asset: { width: 220, height: 230 },
  prompt: { width: 208, height: 112 },
  llm: { width: 208, height: 160 },
  image_generation: { width: 208, height: 190 },
  video_generation: { width: 208, height: 190 },
  comfyui: { width: 208, height: 150 },
  group: { width: 260, height: 150 },
  loop: { width: 208, height: 150 },
  result: { width: 240, height: 200 },
};

export function nodeSize(type: NodeType): NodeSize {
  return NODE_SIZES[type];
}

function actualSize(node: Positioned): NodeSize {
  const fallback = node.type ? nodeSize(node.type) : { width: 240, height: 180 };
  return {
    width: node.measured?.width ?? fallback.width,
    height: node.measured?.height ?? fallback.height,
  };
}

function overlapArea(candidate: Point, candidateSize: NodeSize, node: Positioned): number {
  const size = actualSize(node);
  const left = Math.max(candidate.x - GAP, node.position.x);
  const right = Math.min(candidate.x + candidateSize.width + GAP,
    node.position.x + size.width);
  const top = Math.max(candidate.y - GAP, node.position.y);
  const bottom = Math.min(candidate.y + candidateSize.height + GAP,
    node.position.y + size.height);
  return Math.max(0, right - left) * Math.max(0, bottom - top);
}

function axisPositions(start: number, end: number, reverse: boolean): number[] {
  if (end <= start) return [start];
  const values: number[] = [];
  for (let value = start; value <= end; value += SCAN_STEP) values.push(value);
  if (values.at(-1) !== end) values.push(end);
  return reverse ? values.reverse() : values;
}

export function findVisibleNodePosition(
  nodes: Positioned[],
  topLeft: Point,
  bottomRight: Point,
  side: 'left' | 'right',
  candidateSize: NodeSize,
): Point {
  const maxX = Math.max(topLeft.x, bottomRight.x - candidateSize.width);
  const maxY = Math.max(topLeft.y, bottomRight.y - candidateSize.height);
  const xs = axisPositions(topLeft.x, maxX, side === 'right');
  const ys = axisPositions(topLeft.y, maxY, false);
  for (const x of xs) {
    for (const y of ys) {
      const point = { x, y };
      const area = nodes.reduce(
        (total, node) => total + overlapArea(point, candidateSize, node), 0);
      if (area === 0) return point;
    }
  }

  for (let column = 1; column <= 24; column += 1) {
    const x = side === 'right'
      ? maxX + column * (candidateSize.width + GAP)
      : topLeft.x - column * (candidateSize.width + GAP);
    for (const y of ys) {
      const point = { x, y };
      if (!nodes.some((node) => overlapArea(point, candidateSize, node) > 0)) {
        return point;
      }
    }
  }
  return { x: maxX + 25 * (candidateSize.width + GAP), y: topLeft.y };
}
