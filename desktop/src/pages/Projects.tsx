import { useCallback, useState } from 'react';
import {
  createLink, createWorkspace, getRecord, listCatalog, listHistory, listRecords, listWorkspaces,
  type ProjectLink, type ProjectRecord, type RecordKind, type Workspace,
} from '../api/projects';
import { kindLabels, ProjectRecordEditor, RecordText } from '../components/ProjectRecordEditor';
import { ResearchReports } from '../components/ResearchReports';
import { QueryStatus, useProjectAction, useProjectQuery } from '../components/projectRequests';
import './projects.css';

type Catalog = Map<string, ProjectRecord>;
type CatalogQuery = ReturnType<typeof useProjectQuery<Catalog>>;
type SelectRecord = (id: string) => void;
const PAGE_SIZE = 20;

export function ProjectsPage() {
  const workspaces = useProjectQuery(listWorkspaces);
  const [selected, setSelected] = useState<Workspace>();
  const [created, setCreated] = useState<Workspace[]>([]);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const action = useProjectAction();
  const options = new Map<string, Workspace>();
  for (const w of [...created, ...(selected ? [selected] : []), ...(workspaces.data ?? [])]) {
    options.set(w.workspace_id, w);
  }

  return <section className="projectsPage" aria-label="Projects">
    <header className="kernelHeader"><div>
      <p className="eyebrow">Mission control</p>
      <h1>Projects</h1>
      <p>Track what a project requires, why decisions were made, and the evidence behind them.</p>
      <p className="muted">To inspect or pin research reports, choose a workspace and open a saved evidence
        record. Its Research reports panel is in the record inspector.</p>
    </div></header>
    <section className="kernelPanel">
      <h2>Workspace</h2>
      <div className="projectRow">
        <label className="projectPicker">Select workspace
          <select value={selected?.workspace_id ?? ''} disabled={action.busy}
            onChange={event => setSelected(options.get(event.target.value))}>
            <option value="">Choose a workspace</option>
            {[...options.values()].map(w =>
              <option key={w.workspace_id} value={w.workspace_id}>{w.name} · {w.workspace_id.slice(0, 8)}</option>)}
          </select>
        </label>
        <button type="button" disabled={action.busy} aria-expanded={creating}
          onClick={() => setCreating(!creating)}>{creating ? 'Close form' : 'New workspace'}</button>
      </div>
      <QueryStatus query={workspaces} label="workspaces" />
      {workspaces.data && options.size === 0 && <p className="muted">Create a workspace to start a project.</p>}
      {creating && <form className="projectSection" onSubmit={event => {
        event.preventDefault();
        if (!name.trim()) return;
        void action.run(() => createWorkspace(name.trim(), description), workspace => {
          setCreated(prev => [...prev, workspace]); setSelected(workspace);
          setCreating(false); setName(''); setDescription(''); workspaces.retry();
        });
      }}>
        <fieldset className="projectFields" disabled={action.busy}>
          <label>Workspace name<input required value={name} onChange={e => setName(e.target.value)} /></label>
          <label>Workspace description (optional)<textarea value={description}
            onChange={e => setDescription(e.target.value)} /></label>
        </fieldset>
        {action.error && <p className="kernelError" role="alert">{action.error}</p>}
        <div className="kernelActions"><button disabled={action.busy || !name.trim()}>
          {action.busy ? 'Creating…' : 'Create workspace'}
        </button></div>
      </form>}
    </section>
    {selected && <WorkspaceProject key={selected.workspace_id} workspace={selected} />}
  </section>;
}

function WorkspaceProject({ workspace }: { workspace: Workspace }) {
  const id = workspace.workspace_id;
  const [version, setVersion] = useState(0);
  const [selected, setSelected] = useState('');
  const refresh = () => setVersion(n => n + 1);
  const catalog = useProjectQuery(useCallback((s: AbortSignal) => listCatalog(id, s), [id, version]));
  return <>
    <header className="projectRow projectHeading"><div>
      <p className="eyebrow">Active workspace</p><h2>{workspace.name}</h2>
      {workspace.description && <p className="muted">{workspace.description}</p>}
    </div><button type="button" onClick={refresh}>Refresh project</button></header>
    <div className="kernelWorkbench">
      <RecordBrowser workspace={id} version={version} selected={selected} select={setSelected} />
      <section className="kernelPanel" aria-label="Record inspector">
        {selected ? <RecordInspector key={selected} workspace={id} id={selected} version={version}
          catalog={catalog} select={setSelected} changed={refresh} /> :
          <ProjectRecordEditor workspace={id} onSaved={record => { setSelected(record.record_id); refresh(); }} />}
      </section>
    </div>
    <ProjectHistory key={`${selected}:${version}`} workspace={id} selected={selected}
      catalog={catalog} select={setSelected} />
  </>;
}

function RecordBrowser({ workspace, version, selected, select }: {
  workspace: string; version: number; selected: string; select: SelectRecord;
}) {
  const [text, setText] = useState('');
  const [q, setQ] = useState('');
  const [kind, setKind] = useState<RecordKind | ''>('');
  const [offset, setOffset] = useState(0);
  const results = useProjectQuery(useCallback((s: AbortSignal) =>
    listRecords(workspace, s, PAGE_SIZE + 1, offset, kind, q), [workspace, offset, kind, q, version]));
  return <section className="kernelPanel" aria-label="Record browser">
    <div className="panelHeader"><h2>Records</h2>
      <button type="button" onClick={() => select('')}>New record</button></div>
    <form onSubmit={e => { e.preventDefault(); setQ(text.trim()); setOffset(0); }}>
      <label>Search records<input type="search" value={text} placeholder="Search title, description or type-specific text"
        onChange={e => setText(e.target.value)} /></label>
      <label>Filter by type<select value={kind} onChange={e => { setKind(e.target.value as RecordKind | ''); setOffset(0); }}>
        <option value="">All types</option>
        {Object.entries(kindLabels).map(([v, label]) => <option key={v} value={v}>{label}</option>)}
      </select></label>
      <div className="kernelActions">
        <button>Search</button>
        {(text || q || kind) && <button type="button" onClick={() => {
          setText(''); setQ(''); setKind(''); setOffset(0);
        }}>Clear filters</button>}
      </div>
    </form>
    <QueryStatus query={results} label="records" />
    {results.data && <>
      <p className="muted" role="status">{results.data.length
        ? `Records ${offset + 1}–${offset + Math.min(PAGE_SIZE, results.data.length)}`
        : 'No records found'}{q && ` for “${q}”`}{kind && ` · ${kindLabels[kind]}`}</p>
      <ul className="goalList">{results.data.slice(0, PAGE_SIZE).map(r =>
        <li key={r.record_id}><button type="button" className={selected === r.record_id ? 'active' : ''}
          aria-pressed={selected === r.record_id} onClick={() => select(r.record_id)}>
          <strong>{kindLabels[r.content.kind]} · rev {r.revision}</strong>{r.content.title}
          {r.content.description && <small className="muted projectExcerpt">{r.content.description}</small>}
        </button></li>)}</ul>
      {(offset > 0 || results.data.length > PAGE_SIZE) && <div className="kernelActions">
        <button disabled={!offset} onClick={() => setOffset(offset - PAGE_SIZE)}>Previous records</button>
        <button disabled={results.data.length <= PAGE_SIZE} onClick={() => setOffset(offset + PAGE_SIZE)}>Next records</button>
      </div>}
    </>}
  </section>;
}

function RecordInspector({ workspace, id, version, catalog, select, changed }: {
  workspace: string; id: string; version: number; catalog: CatalogQuery; select: SelectRecord; changed: () => void;
}) {
  const detail = useProjectQuery(useCallback((s: AbortSignal) => getRecord(workspace, id, s), [workspace, id, version]));
  const record = detail.data?.record;
  const [editing, setEditing] = useState<ProjectRecord>();
  return <>
    <QueryStatus query={detail} label="record details" />
    {record && <>
      <p className="eyebrow">{kindLabels[record.content.kind]} · saved revision {record.revision}</p>
      <h2>{record.content.title}</h2>
      <RecordText content={record.content} />
      <small className="muted">Updated {new Date(record.updated_at).toLocaleString()} · {record.record_id}</small>
      {!editing && <div className="kernelActions">
        <button onClick={() => setEditing(record)}>Edit record</button>
      </div>}
    </>}
    {editing && <div className="projectSection"><ProjectRecordEditor initial={editing} latest={record} workspace={workspace}
      onConflict={changed} onCancel={() => setEditing(undefined)}
      onSaved={() => { setEditing(undefined); changed(); }} /></div>}
    {record?.content.kind === 'evidence' && <ResearchReports key={record.revision} record={record} />}
    {detail.data && <RecordLinks record={detail.data.record} links={detail.data.links}
      catalog={catalog} select={select} changed={changed} />}
  </>;
}

function RecordRef({ id, catalog, select }: { id: string; catalog?: Catalog; select: SelectRecord }) {
  const r = catalog?.get(id);
  return <button type="button" className="projectRef" title={id} onClick={() => select(id)}>
    {r ? r.content.title : id}
  </button>;
}

function RecordLinks({ record, links, catalog, select, changed }: {
  record: ProjectRecord; links: ProjectLink[]; catalog: CatalogQuery; select: SelectRecord; changed: () => void;
}) {
  const kind = record.content.kind;
  const relation = kind === 'decision' ? 'addresses' : 'supports';
  const action = useProjectAction();
  const [target, setTarget] = useState('');
  const linked = new Set(links.filter(l => l.source_id === record.record_id).map(l => l.target_id));
  const targets = [...(catalog.data?.values() ?? [])].filter(r => !linked.has(r.record_id) &&
    (r.content.kind === 'requirement' || (kind === 'evidence' && r.content.kind === 'decision')));
  const valid = targets.some(r => r.record_id === target);
  return <section className="projectSection">
    <h2>Links</h2>
    {!links.length && <p className="muted">No links yet.</p>}
    <ul className="projectLinks">{links.map(l => {
      const outgoing = l.source_id === record.record_id;
      return <li key={`${l.source_id}:${l.target_id}:${l.relation}`}>{outgoing ?
        <>This record {l.relation} <RecordRef id={l.target_id} catalog={catalog.data} select={select} /></> :
        <><RecordRef id={l.source_id} catalog={catalog.data} select={select} /> {l.relation} this record</>}</li>;
    })}</ul>
    <QueryStatus query={catalog} label="link targets" />
    {kind === 'requirement' ? <p className="muted">Add incoming links from a decision or evidence record.</p> :
      catalog.data && (targets.length ? <form onSubmit={e => {
        e.preventDefault();
        if (valid) void action.run(() => createLink(record.workspace_id, {
          source_id: record.record_id, target_id: target, relation,
        }), () => { setTarget(''); changed(); });
      }}>
        <label>This {kind} {relation}<select disabled={action.busy} value={valid ? target : ''}
          onChange={e => setTarget(e.target.value)}>
          <option value="">Choose a target record</option>
          {targets.map(r => <option key={r.record_id} value={r.record_id}>
            {kindLabels[r.content.kind]}: {r.content.title} · {r.record_id.slice(0, 8)}
          </option>)}
        </select></label>
        <div className="kernelActions"><button disabled={action.busy || !valid}>
          {action.busy ? 'Linking…' : 'Add link'}
        </button></div>
      </form> : <p className="muted">No unlinked {kind === 'decision' ? 'requirements' : 'requirements or decisions'} available.</p>)}
    {action.error && <p className="kernelError" role="alert">{action.error}</p>}
  </section>;
}

function ProjectHistory({ workspace, selected, select, catalog }: {
  workspace: string; selected: string; select: SelectRecord; catalog: CatalogQuery;
}) {
  const [recordId, setRecordId] = useState(selected);
  const [cursors, setCursors] = useState<number[]>([]);
  const before = cursors.at(-1);
  const entries = useProjectQuery(useCallback((s: AbortSignal) =>
    listHistory(workspace, s, PAGE_SIZE + 1, recordId, before), [workspace, recordId, before]));
  const page = entries.data?.slice(0, PAGE_SIZE);
  return <section className="kernelPanel projectHistory">
    <div className="projectRow"><h2>History</h2>
      <label className="projectPicker">History scope<select value={recordId}
        onChange={e => { setRecordId(e.target.value); setCursors([]); }}>
        <option value="">Entire workspace</option>
        {selected && <option value={selected}>Selected record</option>}
      </select></label>
    </div>
    <QueryStatus query={entries} label="history" />
    {page && (page.length ? <ol className="projectEvents">{page.map(entry =>
      <li key={entry.sequence}>
        <small className="muted">#{entry.sequence} · {new Date(entry.at).toLocaleString()}</small>
        {entry.record && <details>
          <summary>{entry.action === 'created' ? 'Created' : 'Revised'} {kindLabels[entry.record.content.kind].toLowerCase()}
            {' · '}{entry.record.content.title} · rev {entry.record.revision}</summary>
          <RecordText content={entry.record.content} />
          <button type="button" onClick={() => select(entry.record!.record_id)}>Open current record</button>
        </details>}
        {entry.link && <div>Linked: <RecordRef id={entry.link.source_id} catalog={catalog.data} select={select} />
          {' '}{entry.link.relation}{' '}<RecordRef id={entry.link.target_id} catalog={catalog.data} select={select} /></div>}
      </li>)}</ol> : <p className="muted">No history in this view.</p>)}
    {entries.data && (before !== undefined || entries.data.length > PAGE_SIZE) &&
      <div className="kernelActions">
        <button disabled={!cursors.length} onClick={() => setCursors(cursors.slice(0, -1))}>Newer events</button>
        <button disabled={entries.data.length <= PAGE_SIZE}
          onClick={() => setCursors([...cursors, entries.data![PAGE_SIZE - 1].sequence])}>Older events</button>
      </div>}
  </section>;
}
