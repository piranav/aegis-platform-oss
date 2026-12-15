import { Label } from "@/components/ui/label";

export function RequiredLabel({ htmlFor, children }: { htmlFor: string; children: React.ReactNode }) {
  return (
    <Label htmlFor={htmlFor}>
      {children}
      <span className="ml-0.5 text-destructive" aria-hidden>*</span>
      <span className="sr-only"> (required)</span>
    </Label>
  );
}
