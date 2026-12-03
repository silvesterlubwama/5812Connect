/**
 * On the till itself: prove the printer works before a queue forms, and keep an
 * eye on any receipt that did not make it out.
 */
import React, { useEffect, useState } from 'react';
import { FileCheck, Printer, RefreshCw } from 'lucide-react';
import { Button } from '../ui/button';
import { toast } from 'sonner';
import {
  testPrint, testPrintViaBrowser, getTillConfig,
  printQueue, onPrintQueueChange, flushPrintQueue, clearPrintQueue,
} from '../../utils/tillPrinter';

export function TillPrinterCheck({ storeSettings = {} }) {
  const [busy, setBusy] = useState('');
  const [waiting, setWaiting] = useState(printQueue().length);

  useEffect(() => {
    const stop = onPrintQueueChange(() => setWaiting(printQueue().length));
    const tick = setInterval(async () => {
      if (!printQueue().length) return;
      const r = await flushPrintQueue({ silent: true });
      if (r.sent) toast.success(`${r.sent} waiting receipt${r.sent === 1 ? '' : 's'} printed`);
      setWaiting(printQueue().length);
    }, 30000);
    return () => { stop(); clearInterval(tick); };
  }, []);

  const runTest = async () => {
    setBusy('test');
    try {
      if (getTillConfig().connection === 'none') {
        testPrintViaBrowser(storeSettings);
        toast.success('Test receipt sent to the print window');
        return;
      }
      const r = await testPrint(storeSettings);
      if (r.printed) toast.success('Test receipt sent — check the paper');
      else toast.error(r.reason || 'The printer did not take the job');
    } finally { setBusy(''); }
  };

  const retry = async () => {
    setBusy('queue');
    try {
      const r = await flushPrintQueue();
      setWaiting(printQueue().length);
      if (r.sent) toast.success(`${r.sent} receipt${r.sent === 1 ? '' : 's'} printed`);
      else toast.error(r.reason || 'Still cannot reach the printer');
    } finally { setBusy(''); }
  };

  return (
    <>
      <Button
        variant="outline" size="sm" className="h-8 text-xs gap-1" disabled={busy === 'test'}
        onClick={runTest} data-testid="till-test-print-btn"
        title="Print a short test slip — nothing is recorded as a sale"
      >
        <FileCheck size={12} /> {busy === 'test' ? 'Testing…' : 'Test print'}
      </Button>
      {waiting > 0 && (
        <div className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-md bg-amber-50 border border-amber-300 text-xs text-amber-800"
             data-testid="print-queue-indicator">
          <Printer size={12} />
          {waiting} receipt{waiting === 1 ? '' : 's'} waiting
          <Button variant="ghost" size="sm" className="h-5 px-1 text-[11px] gap-1" disabled={busy === 'queue'}
            onClick={retry} data-testid="print-queue-retry">
            <RefreshCw size={10} className={busy === 'queue' ? 'animate-spin' : ''} /> Print now
          </Button>
          <button className="text-[11px] underline opacity-70" data-testid="print-queue-clear"
            onClick={() => { clearPrintQueue(); setWaiting(0); toast.success('Waiting receipts cleared'); }}>
            clear
          </button>
        </div>
      )}
    </>
  );
}

export default TillPrinterCheck;
