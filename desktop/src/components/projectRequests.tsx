import { useEffect, useLayoutEffect, useRef, useState } from 'react';

type Loader<T> = (signal: AbortSignal) => Promise<T>;

export function useProjectQuery<T>(load: Loader<T>) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{
    load: Loader<T>; attempt: number; data?: T; error?: string;
  }>();

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal).then(data => {
      if (!controller.signal.aborted) setResult({ load, attempt, data });
    }).catch(error => {
      if (!controller.signal.aborted) setResult({ load, attempt, error: message(error) });
    });
    return () => controller.abort();
  }, [load, attempt]);

  // Don't show the last query's result, even during the render before effect cleanup.
  const current = result?.load === load && result.attempt === attempt ? result : undefined;
  return {
    data: current?.data, error: current?.error, loading: !current,
    retry: () => setAttempt(n => n + 1),
  };
}

function message(error: unknown) {
  return error instanceof Error ? error.message : 'The request failed.';
}

export function useProjectAction() {
  const mounted = useRef(false);
  const locked = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  async function run<T>(
    perform: () => Promise<T>, saved: (value: T) => void, failed?: (error: unknown) => void,
  ) {
    if (locked.current) return;
    locked.current = true;
    setBusy(true);
    setError('');
    try {
      const value = await perform();
      if (mounted.current) saved(value);
    } catch (reason) {
      if (mounted.current) {
        setError(message(reason));
        failed?.(reason);
      }
    } finally {
      locked.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  return { busy, error, run, clearError: () => setError('') };
}

export function QueryStatus({ query, label }: {
  query: { loading: boolean; error?: string; retry: () => void }; label: string;
}) {
  if (query.error) return <p className="kernelError" role="alert">
    Could not load {label}: {query.error}{' '}
    <button type="button" onClick={query.retry}>Retry {label}</button>
  </p>;
  return query.loading ? <p className="muted" role="status">Loading {label}…</p> : null;
}
