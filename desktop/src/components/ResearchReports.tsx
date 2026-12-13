import { useCallback, useState } from 'react';
import {
  createReportPin, getCampaign, getPinnedReportText, getResearchReportText, listCampaigns, listReportPins,
  type ProjectRecord, type ReportPin, type ReportPinInput, type ResearchRevision, type ResearchScope,
} from '../api/projects';
import { QueryStatus, useProjectAction, useProjectQuery } from './projectRequests';

type PinControls = {
  pins?: ReportPin[];
  evidenceRevision: number;
  pin: (input: ReportPinInput) => void;
};

function origin(ref: ResearchScope & { campaign: string }) {
  return `${ref.owner} / ${ref.project} / ${ref.campaign}`;
}

function VerifiedText({ text }: { text: string }) {
  return <pre className="projectReportText" tabIndex={0}>{text}</pre>;
}

function PinnedReport({ pin }: { pin: ReportPin }) {
  // Resolve the saved pin, not a campaign's current revision or this record's latest revision.
  const report = useProjectQuery(useCallback((s: AbortSignal) => getPinnedReportText(pin, s), [pin]));
  return <>
    <dl className="projectText">
      <dt>Origin (owner / research project / campaign)</dt><dd>{origin(pin)}</dd>
      <dt>Pinned revisions</dt><dd>Report {pin.revision} · Evidence {pin.evidence_revision}</dd>
      <dt>Snapshot SHA-256</dt><dd><code>{pin.snapshot_sha256}</code></dd>
      <dt>Pinned at</dt><dd>{new Date(pin.created_at).toLocaleString()}</dd>
    </dl>
    <QueryStatus query={report} label="pinned report" />
    {report.data && <VerifiedText text={report.data} />}
  </>;
}

function RevisionPreview({ scope, campaign, revision, controls }: {
  scope: ResearchScope; campaign: string; revision: ResearchRevision; controls: PinControls;
}) {
  const report = useProjectQuery(useCallback((s: AbortSignal) =>
    getResearchReportText(scope, campaign, revision.revision, s), [scope, campaign, revision.revision]));
  const input: ReportPinInput = {
    ...scope, campaign, revision: revision.revision, snapshot_sha256: revision.snapshot_sha256,
    evidence_revision: controls.evidenceRevision,
  };
  const alreadyPinned = controls.pins?.some(p => p.owner === scope.owner && p.project === scope.project &&
    p.campaign === campaign && p.revision === input.revision && p.snapshot_sha256 === input.snapshot_sha256 &&
    p.evidence_revision === input.evidence_revision);
  const accepted = revision.state === 'accepted';
  return <>
    <h4>Report preview · revision {revision.revision}</h4>
    <dl className="projectText"><dt>Snapshot SHA-256</dt><dd><code>{input.snapshot_sha256}</code></dd></dl>
    <QueryStatus query={report} label="report preview" />
    {report.data && <VerifiedText text={report.data} />}
    {!accepted && <p className="muted">Only a report revision with an accepted review can be pinned.</p>}
    <div className="kernelActions">
      <button type="button" disabled={!accepted || !report.data || alreadyPinned}
        onClick={() => controls.pin(input)}>{alreadyPinned ? 'Pinned' : `Pin report revision ${input.revision}`}
        {' to evidence revision '}{input.evidence_revision}</button>
    </div>
  </>;
}

function CampaignRevisions({ scope, campaign, controls }: {
  scope: ResearchScope; campaign: string; controls: PinControls;
}) {
  const detail = useProjectQuery(useCallback((s: AbortSignal) => getCampaign(scope, campaign, s), [scope, campaign]));
  const [selected, setSelected] = useState('');
  const history = detail.data?.history;
  const revision = history?.find(r => String(r.revision) === selected);
  return <>
    <QueryStatus query={detail} label="report revisions" />
    {history && (history.length ? <label>Report revision
      <select value={selected} onChange={e => setSelected(e.target.value)}>
        <option value="">Choose a revision to preview</option>
        {history.map(r => <option key={r.revision} value={r.revision}>
          Revision {r.revision} · {r.state.replaceAll('_', ' ')}
        </option>)}
      </select>
    </label> : <p className="muted">No report revisions have been submitted for this campaign.</p>)}
    {revision && <RevisionPreview key={revision.revision} scope={scope} campaign={campaign}
      revision={revision} controls={controls} />}
  </>;
}

function CampaignPicker({ scope, controls }: { scope: ResearchScope; controls: PinControls }) {
  const campaigns = useProjectQuery(useCallback((s: AbortSignal) => listCampaigns(scope, s), [scope]));
  const [selected, setSelected] = useState('');
  return <>
    <QueryStatus query={campaigns} label="research campaigns" />
    {campaigns.data && (campaigns.data.length ? <label>Research campaign
      <select value={selected} onChange={e => setSelected(e.target.value)}>
        <option value="">Choose a campaign</option>
        {campaigns.data.map(id => <option key={id} value={id}>{id}</option>)}
      </select>
    </label> : <p className="muted">No campaigns in {scope.owner} / {scope.project}.</p>)}
    {campaigns.data?.includes(selected) && <CampaignRevisions key={selected} scope={scope}
      campaign={selected} controls={controls} />}
  </>;
}

function ResearchBrowser({ controls }: { controls: PinControls }) {
  const [owner, setOwner] = useState('');
  const [project, setProject] = useState('');
  const [scope, setScope] = useState<ResearchScope>();
  const validKey = /^[a-z][a-z0-9_-]{0,63}$/;
  const validScope = validKey.test(owner.trim()) && validKey.test(project.trim());
  return <>
    <h3>Browse research</h3>
    <p className="muted">Enter a research scope. Its owner and project are independent of this workspace.</p>
    <form onSubmit={e => {
      e.preventDefault();
      if (validScope) setScope({ owner: owner.trim(), project: project.trim() });
    }}>
      <div className="projectRow">
        <label className="projectPicker">Research owner<input required value={owner} placeholder="e.g. ana"
          onChange={e => { setOwner(e.target.value); setScope(undefined); }} /></label>
        <label className="projectPicker">Research project<input required value={project} placeholder="e.g. catalog"
          onChange={e => { setProject(e.target.value); setScope(undefined); }} /></label>
      </div>
      <small className="muted">Use up to 64 lowercase letters, digits, underscores or hyphens, starting with a letter.</small>
      <div className="kernelActions"><button disabled={!validScope}>List campaigns</button></div>
    </form>
    {scope && <CampaignPicker key={`${scope.owner}/${scope.project}`} scope={scope} controls={controls} />}
  </>;
}

export function ResearchReports({ record }: { record: ProjectRecord }) {
  const { workspace_id, record_id, revision } = record;
  const pins = useProjectQuery(useCallback((s: AbortSignal) =>
    listReportPins(workspace_id, record_id, s), [workspace_id, record_id]));
  const [pinId, setPinId] = useState('');
  const selected = pins.data?.find(p => p.pin_id === pinId);
  const action = useProjectAction();
  const [saved, setSaved] = useState('');
  const pin = (input: ReportPinInput) => {
    setSaved('');
    void action.run(() => createReportPin(workspace_id, record_id, input), result => {
      setSaved(`Pinned ${origin(result)}, report revision ${result.revision}, to evidence revision ${result.evidence_revision}.`);
      setPinId(result.pin_id);
      pins.retry();
    });
  };
  return <section className="projectSection" aria-label="Research reports">
    <h2>Research reports</h2>
    <details><summary>Try the catalog example</summary>
      <p>With the sample campaign loaded in the runtime’s research database, select an evidence record in
        any workspace (for example, “Catalog audit”). Enter owner <code>ana</code> and research project
        {' '}<code>catalog</code>, list campaigns and choose <code>trial</code>. Preview revision 1 to inspect
        the requested changes, then preview and pin accepted revision 2. Reopen this record to inspect the pin,
        even after editing the evidence. No research scope is needed to read a saved pin.</p>
      <p>To compare scopes, keep the workspace selected and list campaigns for another research project
        (for example, <code>ana / archive</code>). Only that scope’s campaigns appear; the evidence record
        still lists its original <code>ana / catalog / trial</code> pin.</p>
    </details>
    <div className="projectRow"><h3>Pinned reports</h3>
      <button type="button" disabled={pins.loading || action.busy} onClick={pins.retry}>Refresh pins</button></div>
    <p className="muted">Includes pins from every revision of this evidence record.</p>
    <QueryStatus query={pins} label="report pins" />
    {pins.data && (pins.data.length ? <label>Inspect a saved pin
      <select value={selected?.pin_id ?? ''} onChange={e => setPinId(e.target.value)}>
        <option value="">Choose a pinned report</option>
        {pins.data.map(p => <option key={p.pin_id} value={p.pin_id}>{origin(p)}
          {' · report rev '}{p.revision}{' · evidence rev '}{p.evidence_revision}</option>)}
      </select>
    </label> : <p className="muted">No research reports pinned yet.</p>)}
    {selected && <PinnedReport key={selected.pin_id} pin={selected} />}
    {action.busy && <p className="muted" role="status">Saving report pin…</p>}
    {saved && <p role="status">{saved}</p>}
    <fieldset className="projectFields" disabled={action.busy} onChange={() => { action.clearError(); setSaved(''); }}>
      <ResearchBrowser controls={{ pins: pins.data, evidenceRevision: revision, pin }} />
      {action.error && <p className="kernelError" role="alert">Could not save report pin: {action.error}
        {' '}If the evidence changed, refresh the project and preview again; otherwise retry the pin.</p>}
    </fieldset>
  </section>;
}
