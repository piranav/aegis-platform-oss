import { Check, X } from "lucide-react";

import { PASSWORD_RULES } from "@/lib/password-policy";
import { cn } from "@/lib/utils";

export function PasswordChecklist({ password, email, id }: { password: string; email: string; id?: string }) {
  return (
    <ul id={id} className="grid gap-1 text-xs sm:grid-cols-2" aria-label="Password requirements">
      {PASSWORD_RULES.map((rule) => {
        const ok = rule.passes(password, email);
        return (
          <li key={rule.id} className={cn("flex items-center gap-1.5", ok ? "text-success" : "text-muted-foreground")}>
            {ok ? <Check className="h-3.5 w-3.5 shrink-0" aria-hidden /> : <X className="h-3.5 w-3.5 shrink-0" aria-hidden />}
            <span>{rule.label}</span>
            <span className="sr-only">{ok ? "met" : "not met"}</span>
          </li>
        );
      })}
    </ul>
  );
}
