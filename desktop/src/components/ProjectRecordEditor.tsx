import { useState } from 'react';
import {
  createRecord, ProjectApiError, reviseRecord,
  type ProjectRecord, type RecordContent, type RecordKind,
} from '../api/projects';
import { useProjectAction } from './projectRequests';

export const kindLabels = { requirement: 'Requirement', decision: 'Decision', evidence: 'Evidence' };
const fieldLabels = { requirement: 'Acceptance criteria', decision: 'Rationale', evidence: 'Source' };

function specificField(content: RecordContent) {
  switch (content.kind) {
    case 'requirement': return content.acceptance;
    case 'decision': return content.rationale;
    case 'evidence': return content.source;
  }
}

function contentOf(kind: RecordKind, title: string, description: string, field: string): RecordContent {
  switch (kind) {
    case 'requirement': return { kind, title, description, acceptance: field };
    case 'decision': return { kind, title, description, rationale: field };
    case 'evidence': return { kind, title, description, source: field };
  }
}

export function RecordText({ content }: { content: RecordContent }) {
  return <dl className="projectText">
    {content.description && <><dt>Description</dt><dd>{content.description}</dd></>}
    <dt>{fieldLabels[content.kind]}</dt><dd>{specificField(content)}</dd>
  </dl>;
}

export function ProjectRecordEditor({ workspace, initial, latest, onSaved, onCancel, onConflict }: {
  workspace: string;
  initial?: ProjectRecord;
  latest?: ProjectRecord;
  onSaved: (record: ProjectRecord) => void;
  onCancel?: () => void;
  onConflict?: () => void;
}) {
  // Pin the revision and the draft to when editing began, not the latest background read.
  const [base, setBase] = useState(initial);
  const [kind, setKind] = useState<RecordKind>(initial?.content.kind ?? 'requirement');
  const [title, setTitle] = useState(initial?.content.title ?? '');
  const [description, setDescription] = useState(initial?.content.description ?? '');
  const [field, setField] = useState(initial ? specificField(initial.content) : '');
  const [stale, setStale] = useState(false);
  const action = useProjectAction();
  const unchanged = base && title.trim() === base.content.title &&
    description === base.content.description && field.trim() === specificField(base.content);
  const canSave = !action.busy && !stale && !unchanged && !!title.trim() && !!field.trim();

  function mergeLatest() {
    if (!base || !latest || latest.revision <= base.revision) return;
    if (title === base.content.title) setTitle(latest.content.title);
    if (description === base.content.description) setDescription(latest.content.description);
    if (field === specificField(base.content)) setField(specificField(latest.content));
    setBase(latest);
    setStale(false);
    action.clearError();
  }

  return <form onSubmit={event => {
    event.preventDefault();
    if (!canSave) return;
    const content = contentOf(kind, title.trim(), description, field.trim());
    void action.run(
      () => base ? reviseRecord(base, content) : createRecord(workspace, content),
      onSaved, error => {
        if (base && error instanceof ProjectApiError && error.status === 409) {
          setStale(true);
          onConflict?.();
        }
      },
    );
  }}>
    <h2>{base ? `Edit revision ${base.revision}` : 'New record'}</h2>
    <fieldset disabled={action.busy} className="projectFields">
      {base ? <p className="muted">{kindLabels[kind]} · Record type cannot change.</p> :
        <label>Record type<select value={kind} onChange={event => {
          setKind(event.target.value as RecordKind); setField('');
        }}>{Object.entries(kindLabels).map(([value, name]) =>
          <option key={value} value={value}>{name}</option>)}</select></label>}
      <label>Title<input required maxLength={200} value={title}
        onChange={event => setTitle(event.target.value)} /></label>
      <label>Description (optional)<textarea maxLength={8000} value={description}
        onChange={event => setDescription(event.target.value)} /></label>
      <label>{fieldLabels[kind]}<textarea required maxLength={8000} value={field}
        onChange={event => setField(event.target.value)} /></label>
    </fieldset>
    {stale ? <div className="kernelError" role="alert">
      <p>Your draft was not saved. Compare it with the current saved record before retrying.</p>
      {base && latest && latest.revision > base.revision &&
        <button type="button" onClick={mergeLatest}>Keep my changed fields on revision {latest.revision}</button>}
    </div> : action.error && <p className="kernelError" role="alert">{action.error}</p>}
    <div className="kernelActions">
      <button disabled={!canSave}>
        {action.busy ? 'Saving…' : base ? 'Save revision' : 'Create record'}
      </button>
      {onCancel && <button type="button" onClick={onCancel} disabled={action.busy}>Cancel edit</button>}
    </div>
  </form>;
}
