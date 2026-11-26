import { useEffect, useState } from 'react';
import { useSession } from '../auth/SessionProvider';
import { ApiError, isAbort } from './client';

type Remote<T> = { status: 'loading' } | { status: 'error'; error: unknown } | { status: 'success'; data: T };

export function useRemote<T>(load: (signal: AbortSignal) => Promise<T>, pollMs?: number) {
  const [result, setResult] = useState<Remote<T>>({ status: 'loading' });
  const [revision, setRevision] = useState(0);
  const { expire } = useSession();
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    setResult({ status: 'loading' });
    async function refresh() {
      try {
        const data = await load(controller.signal);
        if (!controller.signal.aborted) setResult({ status: 'success', data });
      } catch (error) {
        if (controller.signal.aborted || isAbort(error)) return;
        if (error instanceof ApiError && error.status === 401) {
          expire();
          return;
        }
        setResult({ status: 'error', error });
      }
      if (pollMs !== undefined && !controller.signal.aborted) timer = setTimeout(() => void refresh(), pollMs);
    }
    void refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [load, revision, expire, pollMs]);
  return { result, retry: () => setRevision(value => value + 1) };
}
