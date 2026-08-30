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
import { CreateMenu } from './CreateMenu';
import { WorkflowTransfer } from './WorkflowTransferPanel';
import { exportWorkflow, type WorkflowFile } from './workflowTransfer';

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

export interface CanvasWorkspaceProps {
  canvas: CanvasRecord;
  onChange: (
    canvas: CanvasRecord,
    options: { recordHistory: boolean; historyBase?: CanvasRecord },
  ) => void;
  onSelectNode: (nodeId: string | null) => void;
  onUndo: () => void;
  onRedo: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onDeleteSelection: (ids: string[]) => void;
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
  runStatusByNode: Record<string, string>;
  focusNodeId: string | null;
}

function Editor({
  canvas,
  onChange,
  onSelectNode,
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
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const selectedIdsRef = useRef<string[]>([]);
  const dragBase = useRef<CanvasRecord | null>(null);
  const clipboard = useRef<WorkflowFile | null>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const previousNodeCount = useRef(canvas.nodes.length);
  const { fitView, screenToFlowPosition, setCenter } = useReactFlow<CanvasNode, CanvasEdge>();

  useEffect(() => {
    const selection = new Set(selectedIdsRef.current);
    setNodes(canvas.nodes.map((node) => selection.has(node.id)
      ? { ...node, selected: true }
      : node));
    setEdges(canvas.edges);
  }, [canvas.id, canvas.revision, canvas.nodes, canvas.edges]);

  useEffect(() => {
    const grew = canvas.nodes.length > previousNodeCount.current;
    previousNodeCount.current = canvas.nodes.length;
    if (!grew) return undefined;
    const frame = window.requestAnimationFrame(() => {
      void fitView({ padding: 0.18, duration: 220 });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [canvas.nodes.length, fitView]);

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

  function nextNodePosition(side: 'left' | 'right'): Point {
    if (nodes.length === 0) return visibleCenter();
    const anchor = side === 'left'
      ? Math.min(...nodes.map((node) => node.position.x))
      : Math.max(...nodes.map((node) => node.position.x));
    return {
      x: anchor + (side === 'left' ? -300 : 300),
      y: nodes.reduce((sum, node) => sum + node.position.y, 0) / nodes.length,
    };
  }

  function keyboard(event: KeyboardEvent<HTMLDivElement>) {
    const command = event.metaKey || event.ctrlKey;
    const target = event.target as HTMLElement;
    const editing = target.matches('input, textarea, select, [contenteditable="true"]');
    if (!editing && (event.key === 'Backspace' || event.key === 'Delete') && selectedIds.length) {
      onDeleteSelection(selectedIds);
      onSelectNode(null);
      selectedIdsRef.current = [];
      setSelectedIds([]);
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
          <CreateMenu onCreate={(type) => onAddNode(
            type, nextNodePosition(type === 'prompt' || type === 'group' ? 'left' : 'right'))} />
          <button type="button" onClick={() => void fitView({ padding: 0.18, duration: 220 })}>适配视图</button>
          <button type="button" disabled={!selectedIds.length}
            onClick={() => onDuplicateSelection(selectedIds, false)}>复制选择</button>
          <button type="button" disabled={!selectedIds.length}
            onClick={() => onDuplicateSelection(selectedIds, true)}>复制并保留输入</button>
          <button className="danger" type="button" disabled={!selectedIds.length}
            onClick={() => {
              onDeleteSelection(selectedIds);
              onSelectNode(null);
              selectedIdsRef.current = [];
              setSelectedIds([]);
            }}>删除选择</button>
          <button type="button" onClick={() => {
            onAutoLayout();
            window.requestAnimationFrame(() => void fitView({ padding: 0.18, duration: 220 }));
          }}>自动布局</button>
          <button type="button" onClick={onUndo} disabled={!canUndo}>撤销</button>
          <button type="button" onClick={onRedo} disabled={!canRedo}>重做</button>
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
          isValidConnection={(connection) => verdict(connection).ok}
          onNodeClick={(_event, node) => onSelectNode(node.id)}
          onSelectionChange={({ nodes: selection }) => {
            const next = selection.map((node) => node.id);
            selectedIdsRef.current = next;
            setSelectedIds((current) =>
              current.length === next.length && current.every(
                (id, index) => id === next[index]) ? current : next);
          }}
          onPaneClick={() => onSelectNode(null)}
          selectionOnDrag
          multiSelectionKeyCode={["Meta", "Control"]}
          fitView
          minZoom={0.2}
          maxZoom={2}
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
