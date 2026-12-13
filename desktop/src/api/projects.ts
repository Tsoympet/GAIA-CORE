import { API_BASE } from './base';

export interface Workspace {
  workspace_id: string;
  name: string;
  description: string;
  created_at: string;
  updated_at: string;
  metadata: Record<string, unknown>;
}

export type RecordContent = { title: string; description: string } & (
  | { kind: 'requirement'; acceptance: string }
  | { kind: 'decision'; rationale: string }
  | { kind: 'evidence'; source: string }
);
export type RecordKind = RecordContent['kind'];

export interface ProjectRecord {
  workspace_id: string;
  record_id: string;
  revision: number;
  created_at: string;
  updated_at: string;
  content: RecordContent;
}

export interface ProjectLink {
  source_id: string;
  target_id: string;
  relation: 'addresses' | 'supports';
  created_at: string;
}

export interface HistoryEntry {
  sequence: number;
  at: string;
  action: 'created' | 'revised' | 'linked';
  record: ProjectRecord | null;
  link: ProjectLink | null;
}

export class ProjectApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

async function requestResponse(path: string, options?: RequestInit) {
  const response = await fetch(`${API_BASE}${path}`, options);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    const message = typeof detail === 'string' ? detail
      : Array.isArray(detail) ? detail.map(issue => issue.msg).join('; ') : '';
    throw new ProjectApiError(response.status, message || `Request failed (${response.status}).`);
  }
  return response;
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  return (await requestResponse(path, options)).json();
}

async function reportText(path: string, signal: AbortSignal) {
  const response = await requestResponse(path, { signal, headers: { Accept: 'text/plain' } });
  if (response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase() !== 'text/plain') {
    throw new Error('Expected a plain-text report from the runtime.');
  }
  const text = await response.text();
  if (!text.trim()) throw new Error('The runtime returned an empty report.');
  return text;
}

function post<T>(path: string, body: object) {
  return request<T>(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}

function newId() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  // Webviews and non-localhost HTTP dev origins may only expose getRandomValues.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

// A lost response doesn't tell us whether the server committed. Keep that intent's
// ID across retries (even if the form remounts); a confirmed save ends the intent.
const pendingIds = new Map<string, string>();
async function replayablePost<T>(path: string, idField: string, body: object): Promise<T> {
  const key = JSON.stringify([path, body]);
  const id = pendingIds.get(key) ?? newId();
  pendingIds.set(key, id);
  try {
    const result = await post<T>(path, { ...body, [idField]: id });
    if (pendingIds.get(key) === id) pendingIds.delete(key);
    return result;
  } catch (error) {
    if (error instanceof ProjectApiError && [400, 404, 409, 422].includes(error.status)) {
      if (pendingIds.get(key) === id) pendingIds.delete(key);
    }
    throw error;
  }
}

function base(workspace: string) {
  return `/workspaces/${encodeURIComponent(workspace)}/project`;
}

export function listWorkspaces(signal: AbortSignal) {
  return request<Workspace[]>('/workspaces', { signal });
}

export function createWorkspace(name: string, description: string) {
  return replayablePost<Workspace>('/workspaces', 'workspace_id', { name, description });
}

export function listRecords(
  workspace: string, signal: AbortSignal, limit: number, offset = 0, kind: RecordKind | '' = '', q = '',
) {
  const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (kind) query.set('kind', kind);
  if (q) query.set('q', q);
  return request<ProjectRecord[]>(`${base(workspace)}/records?${query}`, { signal });
}

export async function listCatalog(workspace: string, signal: AbortSignal) {
  const records = new Map<string, ProjectRecord>();
  const limit = 200;
  for (let offset = 0; ; offset += limit) {
    const page = await listRecords(workspace, signal, limit, offset);
    for (const record of page) records.set(record.record_id, record);
    if (page.length < limit) return records;
  }
}

function recordPath(workspace: string, id: string) {
  return `${base(workspace)}/records/${encodeURIComponent(id)}`;
}

export interface ResearchScope {
  owner: string;
  project: string;
}

export interface ResearchRevision {
  revision: number;
  snapshot_sha256: string;
  state: 'pending_review' | 'changes_requested' | 'accepted';
}

export interface ReportPinInput extends ResearchScope {
  campaign: string;
  revision: number;
  snapshot_sha256: string;
  evidence_revision: number;
}

export interface ReportPin extends ReportPinInput {
  pin_id: string;
  workspace_id: string;
  record_id: string;
  created_at: string;
}

function campaignsPath({ owner, project }: ResearchScope) {
  return `/research/${encodeURIComponent(owner)}/${encodeURIComponent(project)}/campaigns`;
}

export function listCampaigns(scope: ResearchScope, signal: AbortSignal) {
  return request<string[]>(campaignsPath(scope), { signal });
}

function campaignPath(scope: ResearchScope, campaign: string) {
  return `${campaignsPath(scope)}/${encodeURIComponent(campaign)}`;
}

export function getCampaign(scope: ResearchScope, campaign: string, signal: AbortSignal) {
  return request<{ history: ResearchRevision[] }>(campaignPath(scope, campaign), { signal });
}

export function getResearchReportText(scope: ResearchScope, campaign: string, revision: number, signal: AbortSignal) {
  return reportText(`${campaignPath(scope, campaign)}/reports/${revision}/text`, signal);
}

function pinsPath(workspace: string, recordId: string) {
  return `${recordPath(workspace, recordId)}/report-pins`;
}

export function listReportPins(workspace: string, recordId: string, signal: AbortSignal) {
  return request<ReportPin[]>(pinsPath(workspace, recordId), { signal });
}

export function createReportPin(workspace: string, recordId: string, body: ReportPinInput) {
  return post<ReportPin>(pinsPath(workspace, recordId), body);
}

export function getPinnedReportText(pin: ReportPin, signal: AbortSignal) {
  return reportText(`${pinsPath(pin.workspace_id, pin.record_id)}/${encodeURIComponent(pin.pin_id)}/text`, signal);
}

export function getRecord(workspace: string, id: string, signal: AbortSignal) {
  return request<{ record: ProjectRecord; links: ProjectLink[] }>(recordPath(workspace, id), { signal });
}

export function createRecord(workspace: string, content: RecordContent) {
  return replayablePost<ProjectRecord>(`${base(workspace)}/records`, 'operation_id', { content });
}

export function reviseRecord(record: ProjectRecord, content: RecordContent) {
  return replayablePost<ProjectRecord>(`${recordPath(record.workspace_id, record.record_id)}/revisions`,
    'operation_id', { expected_revision: record.revision, content });
}

export function createLink(workspace: string, link: Omit<ProjectLink, 'created_at'>) {
  return post<ProjectLink>(`${base(workspace)}/links`, link);
}

export function listHistory(
  workspace: string, signal: AbortSignal, limit: number, recordId: string, before?: number,
) {
  const query = new URLSearchParams({ limit: String(limit) });
  if (recordId) query.set('record_id', recordId);
  if (before !== undefined) query.set('before', String(before));
  return request<HistoryEntry[]>(`${base(workspace)}/history?${query}`, { signal });
}
