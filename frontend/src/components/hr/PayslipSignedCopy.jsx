/**
 * The signed office copy that comes back from the employee.
 *
 * Scan it as a PDF or photograph it — several scans can sit on one slip, and
 * the slip reads as complete once at least one is on file.
 */
import React, { useRef, useState } from 'react';
import { FileCheck2, Paperclip, Trash2 } from 'lucide-react';
import { Button } from '../ui/button';
import { toast } from 'sonner';
import api from '../../services/api';

export function PayslipSignedCopy({ payslip, onChange }) {
  const scans = payslip.signed_copy || [];
  const fileRef = useRef(null);
  const [busy, setBusy] = useState(false);

  const upload = async (file) => {
    if (!file) return;
    setBusy(true);
    const form = new FormData();
    form.append('file', file);
    try {
      const r = await api.post(`/hr/payslips/${payslip.id}/signed-copy`, form,
        { headers: { 'Content-Type': 'multipart/form-data' } });
      onChange({ ...payslip, signed_copy: [...scans, r.data.signed_copy], signed_at: r.data.signed_copy.uploaded_at });
      toast.success('Signed copy filed');
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not file that scan');
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  const remove = async (scanId) => {
    try {
      await api.delete(`/hr/payslips/${payslip.id}/signed-copy/${scanId}`);
      const left = scans.filter(s => s.id !== scanId);
      onChange({ ...payslip, signed_copy: left, signed_at: left.length ? payslip.signed_at : null });
      toast.success('Scan removed');
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not remove that scan');
    }
  };

  return (
    <div className="flex items-center gap-1" data-testid={`payslip-signed-${payslip.id}`}>
      <input ref={fileRef} type="file" accept="application/pdf,image/*" className="hidden"
        data-testid={`payslip-signed-input-${payslip.id}`}
        onChange={e => upload(e.target.files?.[0])} />
      {scans.length > 0 ? (
        <>
          <a href={scans[scans.length - 1].url} target="_blank" rel="noreferrer"
             className="inline-flex items-center gap-1 text-[10px] font-medium text-emerald-700 hover:underline"
             title={`Signed copy filed ${String(payslip.signed_at || '').slice(0, 10)}`}
             data-testid={`payslip-signed-link-${payslip.id}`}>
            <FileCheck2 size={12} /> Signed{scans.length > 1 ? ` ×${scans.length}` : ''}
          </a>
          <Button size="sm" variant="ghost" className="h-7 w-7 p-0 text-destructive"
            title="Remove the latest scan" data-testid={`payslip-signed-remove-${payslip.id}`}
            onClick={() => remove(scans[scans.length - 1].id)}>
            <Trash2 size={11} />
          </Button>
        </>
      ) : null}
      <Button size="sm" variant="ghost" className="h-7 text-xs gap-1" disabled={busy}
        title={scans.length ? 'Add another page of the signed copy' : 'Upload the signed office copy'}
        data-testid={`payslip-signed-upload-${payslip.id}`}
        onClick={() => fileRef.current?.click()}>
        <Paperclip size={12} /> {busy ? 'Filing…' : (scans.length ? 'Add page' : 'Signed copy')}
      </Button>
    </div>
  );
}

export default PayslipSignedCopy;
