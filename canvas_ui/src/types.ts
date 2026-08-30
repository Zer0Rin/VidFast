export type NodeType =
  | 'asset' | 'prompt' | 'llm' | 'image_generation' | 'video_generation'
  | 'comfyui' | 'group' | 'loop' | 'result';
export type AssetKind = 'image' | 'video' | 'audio';
export type ParameterValue = string | number | boolean;
export type CanvasKind = 'classic' | 'smart';
export type ComposerMode =
  | 'codex_llm' | 'codex_image' | 'vidfast_llm' | 'vidfast_video' | 'comfyui';

export interface Point {
  x: number;
  y: number;
}

export interface CanvasViewport extends Point {
  zoom: number;
}

type CanvasNodeBase<
  TType extends NodeType,
  TData extends Record<string, unknown>,
> = FlowNode<TData, TType>;

export interface AssetNodeData extends Record<string, unknown> {
  asset_id: string;
  display_name?: string;
  kind?: AssetKind;
}

export interface PromptNodeData extends Record<string, unknown> {
  text: string;
}

export interface VideoGenerationNodeData extends Record<string, unknown> {
  model_id: string;
  parameters: Record<string, ParameterValue>;
  save_name?: string;
  run_id?: string;
  task_id?: string;
  status?: string;
}

export interface LlmNodeData extends Record<string, unknown> {
  prompt: string;
  system_prompt?: string;
  model?: string;
  parameters: Record<string, ParameterValue>;
  run_id?: string;
  status?: string;
  output_text?: string;
}

export interface ImageGenerationNodeData extends Record<string, unknown> {
  prompt: string;
  model?: string;
  parameters: Record<string, ParameterValue>;
  run_id?: string;
  status?: string;
}

export interface ComfyUINodeData extends Record<string, unknown> {
  workflow_id?: string;
  parameters: Record<string, ParameterValue>;
  run_id?: string;
  status?: string;
}

export interface GroupNodeData extends Record<string, unknown> {
  label?: string;
  color?: string;
}

export interface LoopNodeData extends Record<string, unknown> {
  iterations: number;
  label?: string;
}

export interface ResultNodeData extends Record<string, unknown> {
  run_id: string;
  task_id?: string;
  media_url?: string;
  completed_at: number;
  source?: 'codex' | 'native_llm' | 'video' | 'comfyui';
  output_kind?: 'text' | 'image' | 'video' | 'audio' | 'mixed';
  text?: string;
  asset_ids?: string[];
  summary?: string;
  status?: string;
}

export type AssetNode = CanvasNodeBase<'asset', AssetNodeData>;
export type PromptNode = CanvasNodeBase<'prompt', PromptNodeData>;
export type LlmNode = CanvasNodeBase<'llm', LlmNodeData>;
export type ImageGenerationNode = CanvasNodeBase<
  'image_generation', ImageGenerationNodeData
>;
export type VideoGenerationNode = CanvasNodeBase<
  'video_generation', VideoGenerationNodeData
>;
export type ComfyUINode = CanvasNodeBase<'comfyui', ComfyUINodeData>;
export type GroupNode = CanvasNodeBase<'group', GroupNodeData>;
export type LoopNode = CanvasNodeBase<'loop', LoopNodeData>;
export type ResultNode = CanvasNodeBase<'result', ResultNodeData>;
export type CanvasNode =
  | AssetNode | PromptNode | LlmNode | ImageGenerationNode
  | VideoGenerationNode | ComfyUINode | GroupNode | LoopNode | ResultNode;

export interface CanvasEdge {
  id: string;
  source: string;
  target: string;
  sourceHandle?: string;
  targetHandle?: string;
}

export type CanvasPatchOperation =
  | { op: 'add_nodes'; nodes: CanvasNode[] }
  | { op: 'update_nodes'; updates: Array<{
      id: string; data: Record<string, unknown>;
    }> }
  | { op: 'move_nodes'; positions: Record<string, Point> }
  | { op: 'connect_nodes'; edges: CanvasEdge[] }
  | { op: 'delete_nodes'; ids: string[] }
  | { op: 'set_project'; project_id: string }
  | { op: 'set_codex_binding'; binding: CodexBinding };

export interface CanvasDocument {
  title: string;
  composer?: SmartComposerState | null;
  nodes: CanvasNode[];
  edges: CanvasEdge[];
  viewport: CanvasViewport;
}

export interface CanvasRecord extends CanvasDocument {
  schema_version: 2;
  id: string;
  project_id: string;
  kind: CanvasKind;
  codex_binding: CodexBinding;
  composer: SmartComposerState | null;
  revision: number;
  created_at: number;
  updated_at: number;
  deleted_at: number | null;
}

export interface CodexBinding {
  status: 'unbound' | 'prompt_ready' | 'handed_off';
  prompt_version: number;
  last_handoff_at: number | null;
}

export interface SmartComposerState {
  mode: ComposerMode;
  prompt: string;
  parameters: Record<string, ParameterValue>;
  selected_asset_ids: string[];
}

export interface Project {
  id: string;
  name: string;
  created_at: number;
  updated_at: number;
  deleted_at: number | null;
}

export interface AssetRecord {
  id: string;
  project_id: string;
  kind: AssetKind;
  display_name: string;
  stored_name: string;
  sha256: string;
  size: number;
  mime_type: string;
  created_at: number;
  deleted_at: number | null;
}

export interface ModelParameter {
  name: string;
  label: string;
  type: 'text' | 'textarea' | 'integer' | 'select' | 'boolean';
  default: ParameterValue;
  min?: number;
  max?: number;
  options?: string[];
}

export interface ModelDefinition {
  id: string;
  label: string;
  adapter: string;
  parameters: ModelParameter[];
  assets: Record<AssetKind, {
    extensions: string[];
    max_count: number;
  }>;
  warnings: {
    billing_note?: string;
    image_cost_after?: number;
    image_cost_each?: number;
  };
}

export interface PublicJob {
  id: string;
  status?: string | null;
  model?: string | null;
  prompt?: string | null;
  task_id?: string | null;
  source_url?: string | null;
  media_url?: string | null;
  error?: string | null;
  created_at?: number | null;
  updated_at?: number | null;
  source?: 'quick' | 'canvas' | null;
  canvas_id?: string | null;
  node_id?: string | null;
  run_id?: string | null;
  provider?: string | null;
  workflow_id?: string | null;
  result_asset_ids?: string[];
  attached?: boolean | null;
}

export interface ComfyWorkflowParameter {
  name: string;
  type: 'text' | 'integer' | 'number' | 'boolean';
  default: ParameterValue;
  min?: number;
  max?: number;
}

export interface ComfyWorkflowSummary {
  id: string;
  name: string;
  parameter_count: number;
  asset_count: number;
  parameters: ComfyWorkflowParameter[];
}

export interface NativeLLMProvider {
  name: string;
  base_url: string;
  models: string[];
  default_model: string;
  configured: boolean;
}

export interface NativeLLMConfigInput {
  name: string;
  base_url: string;
  models: string[];
  default_model: string;
  api_key: string;
}

export interface NativeLLMRunResult {
  run_id: string;
  result_node_id: string;
  text: string;
  model: string;
  usage: Record<string, unknown> | null;
  canvas: CanvasRecord;
}

export interface RunSnapshotAsset {
  field_id: string;
  asset_id: string;
  kind: AssetKind;
  role: 'reference' | 'first_frame' | 'last_frame';
  sha256: string;
  name: string;
  label: string;
}

export interface RunSnapshot {
  schema_version: 1;
  kind?: 'comfyui';
  canvas_id: string;
  node_id: string;
  run_id: string;
  canvas_revision: number;
  model: string;
  prompt: string;
  parameters: Record<string, ParameterValue>;
  save_name: string;
  assets: RunSnapshotAsset[];
}

export interface PreparedRun {
  confirmation_token: string;
  expires_at: number;
  snapshot: RunSnapshot;
  request: Record<string, unknown>;
  asset_ids: Record<string, string>;
  summary: {
    model: string;
    prompt: string;
    parameters: Record<string, ParameterValue>;
    assets: Array<{ label: string; name: string; role: string }>;
    media_reports: Array<{
      label: string;
      name: string;
      kind: AssetKind;
      mime_type: string;
      size: number;
    }>;
    warnings: string[];
    estimated_extra_image_cost: number;
    billing_note?: string | null;
  };
}

export interface SubmitRunRequest {
  confirmation_token: string;
  snapshot: RunSnapshot;
}

export interface PendingResult {
  id: string;
  run_id: string;
  node_id: string;
  task_id: string;
  media_url: string;
  completed_at: number;
}

export interface CanvasBootstrap {
  session_token: string;
  configured: boolean;
  base_url: string;
  models: ModelDefinition[];
  projects?: Project[];
  canvases?: CanvasRecord[];
  assets?: AssetRecord[];
  codex_requests?: CodexRequest[];
  codex_unattached?: CodexDeliveryResult[];
  jobs?: PublicJob[];
  comfyui_workflows?: ComfyWorkflowSummary[];
  comfyui_config?: { base_urls: string[] };
  llm_provider?: NativeLLMProvider;
  warning?: string | null;
}

export type CodexRequestMode = 'codex_llm' | 'codex_image' | 'workflow';
export type CodexRequestStatus =
  | 'waiting_codex' | 'claimed' | 'failed' | 'cancelled'
  | 'quarantined' | 'imported';

export interface CodexDeliveryResult {
  run_id: string;
  canvas_id: string;
  node_id: string | null;
  output_kind: 'text' | 'image' | 'video' | 'audio' | 'mixed';
  text: string;
  asset_ids: string[];
  summary: string;
  attached: boolean;
  created: boolean;
  imported_at: number;
}

export interface CodexRequest {
  schema_version: 1;
  canvas_id: string;
  project_id: string;
  run_id: string;
  node_id: string | null;
  node_ids: string[];
  mode: CodexRequestMode;
  status: CodexRequestStatus;
  canvas_revision: number;
  snapshot: Record<string, unknown>;
  created_at: number;
  updated_at: number;
  claimed_at: number | null;
  error: string | null;
  delivery_result: CodexDeliveryResult | null;
}

export interface ResultReconciliation {
  created: boolean;
  result: ResultNode;
  canvas: CanvasRecord;
}
import type { Node as FlowNode } from '@xyflow/react';
