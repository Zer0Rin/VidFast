import {
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
  useReactFlow,
  type Connection,
  type EdgeChange,
  type NodeChange,
  type NodeTypes,
} from '@xyflow/react';
import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import '@xyflow/react/dist/style.css';

import type {
  AssetRecord,
  CanvasDocument,
  CanvasEdge,
  CanvasNode,
  CanvasRecord,
  NativeLLMProvider,
  NodeType,
  Point,
} from '../types';
import { AssetImporter } from '../components/AssetImporter';
import { AssetNode } from '../nodes/AssetNode';
import { PromptNode } from '../nodes/PromptNode';
import { LlmNode } from '../nodes/LlmNode';
import { ImageGenerationNode } from '../nodes/ImageGenerationNode';
import { ComfyUINode } from '../nodes/ComfyUINode';
import { GroupNode } from '../nodes/GroupNode';
import { LoopNode } from '../nodes/LoopNode';
import { ResultNode } from '../nodes/ResultNode';
import {
  GenerationRuntimeContext,
  VideoGenerationNode,
} from '../nodes/VideoGenerationNode';
import { validateConnection } from './connectionRules';
import type { ConnectionLike } from './connectionRules';
import { CreateMenu, PaneCreateMenu } from './CreateMenu';
import { WorkflowTransfer } from './WorkflowTransferPanel';
import { exportWorkflow, type WorkflowFile } from './workflowTransfer';
import { findVisibleNodePosition, nodeSize } from './nodePlacement';

const nodeTypes = {
  asset: AssetNode,
  prompt: PromptNode,
  llm: LlmNode,
  image_generation: ImageGenerationNode,
  video_generation: VideoGenerationNode,
  comfyui: ComfyUINode,
  group: GroupNode,
  loop: LoopNode,
  result: ResultNode,
} as unknown as NodeTypes;

const SAFE_FIT_VIEW = {
  padding: { top: '140px', right: '36px', bottom: '180px', left: '36px' },
  duration: 220,
} as const;

export interface CanvasWorkspaceProps {
  canvas: CanvasRecord;
  onChange: (
    canvas: CanvasRecord,
    options: { recordHistory: boolean; historyBase?: CanvasRecord },
  ) => void;
  onSelectNode: (nodeId: string | null) => void;
  onSelectNodes: (nodeIds: string[]) => void;
  onUndo: () => void;
  onRedo: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onDeleteSelection: (nodeIds: string[], edgeIds: string[]) => void;
  onAddNode: (type: NodeType, position: Point) => void;
  onDuplicateSelection: (ids: string[], keepIncoming: boolean) => void;
  onAppendWorkflow: (document: CanvasRecord, offset: Point) => void;
  onAutoLayout: () => void;
  onImportAsset: (projectId: string, file: File) => Promise<AssetRecord>;
  onExportWorkflowPackage: (
    projectId: string, workflow: Record<string, unknown>) => Promise<Blob>;
  onImportWorkflowPackage: (
    projectId: string, file: File) => Promise<CanvasDocument>;
  onRunGeneration: (nodeId: string) => void;
  llmProvider?: NativeLLMProvider | undefined;
  onRunSmartLLM?: (() => Promise<void>) | undefined;
  runStatusByNode: Record<string, string>;
  focusNodeId: string | null;
}

function Editor({
  canvas,
  onChange,
  onSelectNode,
  onSelectNodes,
  onUndo,
  onRedo,
  canUndo,
  canRedo,
  onDeleteSelection,
  onAddNode,
  onDuplicateSelection,
  onAppendWorkflow,
  onAutoLayout,
  onImportAsset,
  onExportWorkflowPackage,
  onImportWorkflowPackage,
  onRunGeneration,
  runStatusByNode,
  focusNodeId,
}: CanvasWorkspaceProps) {
  const [nodes, setNodes] = useNodesState<CanvasNode>(canvas.nodes);
  const [edges, setEdges] = useEdgesState<CanvasEdge>(canvas.edges);
  const [connectionError, setConnectionError] = useState<string | null>(null);
  const [shortcutOpen, setShortcutOpen] = useState(false);
  const [paneCreate, setPaneCreate] = useState<{
    screen: Point;
    flow: Point;
  } | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [selectedEdgeIds, setSelectedEdgeIds] = useState<string[]>([]);
  const selectedIdsRef = useRef<string[]>([]);
  const selectedEdgeIdsRef = useRef<string[]>([]);
  const dragBase = useRef<CanvasRecord | null>(null);
  const clipboard = useRef<WorkflowFile | null>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const { fitView, screenToFlowPosition, setCenter, setViewport } =
    useReactFlow<CanvasNode, CanvasEdge>();

  useEffect(() => {
    if (dragBase.current !== null) return;
    const selection = new Set(selectedIdsRef.current);
    setNodes(canvas.nodes.map((node) => selection.has(node.id)
      ? { ...node, selected: true }
      : node));
    const edgeSelection = new Set(selectedEdgeIdsRef.current);
    setEdges(canvas.edges.map((edge) => edgeSelection.has(edge.id)
      ? { ...edge, selected: true }
      : edge));
  }, [canvas.id, canvas.revision, canvas.nodes, canvas.edges]);

  useEffect(() => {
    if (!focusNodeId) return;
    const node = nodes.find((item) => item.id === focusNodeId);
    if (node) {
      void setCenter(node.position.x + 104, node.position.y + 80, {
        zoom: 1,
        duration: 300,
      });
    }
  }, [focusNodeId, nodes, setCenter]);

  useEffect(() => {
    void setViewport(canvas.viewport, { duration: 0 });
  }, [canvas.id, setViewport]);

  function publish(nextNodes: CanvasNode[], nextEdges: CanvasEdge[],
                   recordHistory: boolean, historyBase?: CanvasRecord) {
    const options = historyBase === undefined
      ? { recordHistory }
      : { recordHistory, historyBase };
    const storedNodes = nextNodes.map(({ id, type, position, data }) => ({
      id, type, position: { x: position.x, y: position.y }, data,
    })) as CanvasNode[];
    const storedEdges = nextEdges.map((edge) => {
      const stored: CanvasEdge = {
        id: edge.id,
        source: edge.source,
        target: edge.target,
      };
      if (edge.sourceHandle) stored.sourceHandle = edge.sourceHandle;
      if (edge.targetHandle) stored.targetHandle = edge.targetHandle;
      return stored;
    });
    onChange({ ...canvas, nodes: storedNodes, edges: storedEdges }, options);
  }

  function handleNodesChange(changes: NodeChange<CanvasNode>[]) {
    const meaningful = changes.filter((change) =>
      change.type === 'position' || change.type === 'remove' || change.type === 'add');
    const next = applyNodeChanges(changes, nodes);
    setNodes(next);
    if (meaningful.length === 0) return;
    const dragging = meaningful.some((change) =>
      change.type === 'position' && change.dragging === true);
    const dragEnded = meaningful.some((change) =>
      change.type === 'position' && change.dragging === false);
    if (dragging && dragBase.current === null) {
      dragBase.current = canvas;
    }
    if (dragging) return;
    if (dragEnded) {
      const base = dragBase.current ?? canvas;
      dragBase.current = null;
      publish(next, edges, true, base);
    } else {
      publish(next, edges, true);
    }
  }

  function handleEdgesChange(changes: EdgeChange<CanvasEdge>[]) {
    const next = applyEdgeChanges(changes, edges);
    setEdges(next);
    if (changes.some((change) => change.type !== 'select')) {
      publish(nodes, next, true);
    }
  }

  function verdict(connection: ConnectionLike) {
    const result = validateConnection(connection, nodes, edges);
    setConnectionError(result.ok ? null : result.message);
    return result;
  }

  function handleConnect(connection: Connection) {
    if (!verdict(connection).ok) return;
    const next = addEdge({
      ...connection,
      id: `edge-${crypto.randomUUID()}`,
    }, edges) as CanvasEdge[];
    setEdges(next);
    publish(nodes, next, true);
  }

  function visibleCenter(): Point {
    const bounds = workspaceRef.current?.getBoundingClientRect();
    return screenToFlowPosition({
      x: (bounds?.left ?? 0) + (bounds?.width ?? window.innerWidth) / 2,
      y: (bounds?.top ?? 0) + (bounds?.height ?? window.innerHeight) / 2,
    });
  }

  function nextNodePlacement(type: NodeType): { position: Point; needsFit: boolean } {
    const bounds = workspaceRef.current?.getBoundingClientRect();
    if (!bounds) return { position: visibleCenter(), needsFit: false };
    const toolbar = workspaceRef.current?.querySelector('.flow-toolbar')
      ?.getBoundingClientRect();
    const usableTop = Math.max(bounds.top + 72, (toolbar?.bottom ?? bounds.top) + 16);
    const topLeft = screenToFlowPosition({ x: bounds.left + 20, y: usableTop });
    const bottomRight = screenToFlowPosition({
      x: bounds.right - 20,
      y: bounds.bottom - 92,
    });
    const side = type === 'prompt' || type === 'group' ? 'left' : 'right';
    const size = nodeSize(type);
    const position = findVisibleNodePosition(
      nodes, topLeft, bottomRight, side, size);
    return {
      position,
      needsFit: position.x < topLeft.x || position.y < topLeft.y ||
        position.x + size.width > bottomRight.x ||
        position.y + size.height > bottomRight.y,
    };
  }

  function createToolbarNode(type: NodeType) {
    const placement = nextNodePlacement(type);
    onAddNode(type, placement.position);
    if (placement.needsFit) {
      window.requestAnimationFrame(() => window.requestAnimationFrame(
        () => void fitView(SAFE_FIT_VIEW)));
    }
  }

  function openPaneCreateMenu(event: {
    preventDefault: () => void;
    clientX: number;
    clientY: number;
  }) {
    event.preventDefault();
    const bounds = workspaceRef.current?.getBoundingClientRect();
    const x = Math.max(10, Math.min(
      (bounds?.width ?? window.innerWidth) - 310,
      event.clientX - (bounds?.left ?? 0),
    ));
    const y = Math.max(56, Math.min(
      (bounds?.height ?? window.innerHeight) - 210,
      event.clientY - (bounds?.top ?? 0),
    ));
    setPaneCreate({
      screen: { x, y },
      flow: screenToFlowPosition({ x: event.clientX, y: event.clientY }),
    });
  }

  function keyboard(event: KeyboardEvent<HTMLDivElement>) {
    const command = event.metaKey || event.ctrlKey;
    const target = event.target as HTMLElement;
    const editing = target.matches('input, textarea, select, [contenteditable="true"]');
    if (event.key === 'Escape' && shortcutOpen) {
      setShortcutOpen(false);
      event.preventDefault();
    } else if (!editing && command && event.key.toLowerCase() === 'z') {
      if (event.shiftKey) onRedo();
      else onUndo();
      event.preventDefault();
    } else if (!editing && (event.key === 'Backspace' || event.key === 'Delete') &&
        (selectedIds.length || selectedEdgeIds.length)) {
      onDeleteSelection(selectedIds, selectedEdgeIds);
      onSelectNode(null);
      selectedIdsRef.current = [];
      selectedEdgeIdsRef.current = [];
      setSelectedIds([]);
      setSelectedEdgeIds([]);
      event.preventDefault();
    } else if (command && event.key.toLowerCase() === 'c' && selectedIds.length) {
      clipboard.current = exportWorkflow(canvas, selectedIds);
      event.preventDefault();
    } else if (command && event.key.toLowerCase() === 'v' && clipboard.current) {
      onAppendWorkflow({
        ...canvas,
        nodes: clipboard.current.nodes,
        edges: clipboard.current.edges,
      }, { x: 36, y: 36 });
      event.preventDefault();
    } else if (event.altKey && event.key.toLowerCase() === 'd' && selectedIds.length) {
      onDuplicateSelection(selectedIds, event.shiftKey);
      event.preventDefault();
    }
  }

  return (
    <div className="flow-workspace" ref={workspaceRef} tabIndex={0} onKeyDown={keyboard}>
      <div className="flow-toolbar">
        <span>{canvas.title}</span>
        <div>
          <CreateMenu onCreate={createToolbarNode} />
          <button type="button" onClick={() => void fitView(SAFE_FIT_VIEW)}>适配视图</button>
          <button type="button" disabled={!selectedIds.length}
            onClick={() => onDuplicateSelection(selectedIds, false)}>复制选择</button>
          <button type="button" disabled={!selectedIds.length}
            onClick={() => onDuplicateSelection(selectedIds, true)}>复制并保留输入</button>
          <button className="danger" type="button"
            disabled={!selectedIds.length && !selectedEdgeIds.length}
            onClick={() => {
              onDeleteSelection(selectedIds, selectedEdgeIds);
              onSelectNode(null);
              selectedIdsRef.current = [];
              selectedEdgeIdsRef.current = [];
              setSelectedIds([]);
              setSelectedEdgeIds([]);
            }}>删除选择</button>
          <button type="button" onClick={() => {
            onAutoLayout();
            window.requestAnimationFrame(() => void fitView(SAFE_FIT_VIEW));
          }}>自动布局</button>
          <button type="button" onClick={onUndo} disabled={!canUndo}>撤销</button>
          <button type="button" onClick={onRedo} disabled={!canRedo}>重做</button>
          <button type="button" onClick={() => setShortcutOpen(true)}>快捷键</button>
          <WorkflowTransfer
            canvas={canvas}
            selectedIds={selectedIds}
            onImport={(document) => onAppendWorkflow(
              { ...canvas, ...document }, { x: 48, y: 48 })}
            onExportPackage={(workflow) => onExportWorkflowPackage(
              canvas.project_id, workflow)}
            onImportPackage={(file) => onImportWorkflowPackage(
              canvas.project_id, file)}
          />
        </div>
      </div>
      {connectionError && <p className="connection-error" role="alert">{connectionError}</p>}
      {shortcutOpen && (
        <div className="dialog-backdrop" role="presentation" onMouseDown={() => setShortcutOpen(false)}>
          <section className="shortcut-dialog" role="dialog" aria-modal="true"
            aria-labelledby="canvas-shortcut-title" onMouseDown={(event) => event.stopPropagation()}>
            <header>
              <div><span>CANVAS</span><h2 id="canvas-shortcut-title">画布快捷键</h2></div>
              <button type="button" onClick={() => setShortcutOpen(false)}>关闭</button>
            </header>
            <dl>
              <div><dt><kbd>双击</kbd></dt><dd>双击空白处打开节点菜单</dd></div>
              <div><dt><kbd>右键</kbd></dt><dd>右键空白处打开节点菜单</dd></div>
              <div><dt><kbd>拖动空白</kbd></dt><dd>框选多个节点</dd></div>
              <div><dt><kbd>⌘/Ctrl C</kbd> <kbd>⌘/Ctrl V</kbd></dt><dd>复制、粘贴选择</dd></div>
              <div><dt><kbd>Alt D</kbd></dt><dd>复制选择；同时按 Shift 保留输入连线</dd></div>
              <div><dt><kbd>⌘/Ctrl Z</kbd></dt><dd>撤销；同时按 Shift 重做</dd></div>
              <div><dt><kbd>Delete</kbd></dt><dd>删除选中节点或连线</dd></div>
            </dl>
          </section>
        </div>
      )}
      <AssetImporter
        projectId={canvas.project_id}
        upload={onImportAsset}
        toCanvasPosition={screenToFlowPosition}
        onCreateNode={(node) => {
          const next = [...nodes, node];
          setNodes(next);
          publish(next, edges, true);
        }}
      />
      {paneCreate && <PaneCreateMenu
        position={paneCreate.screen}
        onCreate={(type) => onAddNode(type, paneCreate.flow)}
        onClose={() => setPaneCreate(null)}
      />}
      <GenerationRuntimeContext.Provider value={{
        onRun: onRunGeneration,
        statusByNode: runStatusByNode,
      }}>
        <ReactFlow<CanvasNode, CanvasEdge>
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onNodesChange={handleNodesChange}
          onEdgesChange={handleEdgesChange}
          onConnect={handleConnect}
          onMoveEnd={(_event, viewport) => {
            if (viewport.x === canvas.viewport.x &&
                viewport.y === canvas.viewport.y &&
                viewport.zoom === canvas.viewport.zoom) return;
            onChange({ ...canvas, viewport }, { recordHistory: false });
          }}
          onDoubleClick={(event) => {
            if ((event.target as Element).classList.contains('react-flow__pane')) {
              openPaneCreateMenu(event);
            }
          }}
          onPaneContextMenu={openPaneCreateMenu}
          isValidConnection={(connection) => verdict(connection).ok}
          onNodeClick={(_event, node) => onSelectNode(node.id)}
          onSelectionChange={({ nodes: selection, edges: edgeSelection }) => {
            const next = selection.map((node) => node.id);
            const nextEdges = edgeSelection.map((edge) => edge.id);
            selectedIdsRef.current = next;
            selectedEdgeIdsRef.current = nextEdges;
            onSelectNodes(next);
            setSelectedIds((current) =>
              current.length === next.length && current.every(
                (id, index) => id === next[index]) ? current : next);
            setSelectedEdgeIds((current) =>
              current.length === nextEdges.length && current.every(
                (id, index) => id === nextEdges[index]) ? current : nextEdges);
          }}
          onPaneClick={() => {
            setPaneCreate(null);
            onSelectNode(null);
          }}
          selectionOnDrag
          multiSelectionKeyCode={["Meta", "Control"]}
          minZoom={0.2}
          maxZoom={2}
          defaultViewport={canvas.viewport}
          zoomOnDoubleClick={false}
          deleteKeyCode={null}
        >
          <Background variant={BackgroundVariant.Dots} gap={20} size={1} color="#9baab3" />
          <Controls showInteractive={false} position="bottom-left" />
          <MiniMap
            position="bottom-right"
            pannable
            zoomable
            nodeColor={(node) => node.type === 'result' ? '#5b9277'
              : node.type === 'video_generation' ? '#d69a3a'
                : node.type === 'llm' || node.type === 'image_generation'
                  ? '#3f6f88' : '#8798a3'}
          />
        </ReactFlow>
      </GenerationRuntimeContext.Provider>
    </div>
  );
}

export function CanvasWorkspace(props: CanvasWorkspaceProps) {
  return (
    <ReactFlowProvider>
      <Editor {...props} />
    </ReactFlowProvider>
  );
}
