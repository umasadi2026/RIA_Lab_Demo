// shadcn/ui Button pattern, adapted for the three workbench variants.
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { clsx } from "clsx";
import { twMerge } from "tailwind-merge";
const variants = cva(
  "inline-flex items-center justify-center gap-2 rounded-lg px-4 py-2 transition-colors disabled:opacity-50",
  {
    variants: {
      variant: {
        primary: "bg-violet-200 hover:bg-violet-300 border border-violet-400",
        quiet: "hover:bg-violet-100",
        hero: "bg-blue-700 text-white hover:bg-blue-800 text-xl px-7 py-4",
      },
    },
    defaultVariants: { variant: "primary" },
  },
);
export function Button({
  variant,
  className,
  asChild,
  ...props
}: React.ComponentProps<"button"> &
  VariantProps<typeof variants> & { asChild?: boolean }) {
  const C = asChild ? Slot : "button";
  return (
    <C className={twMerge(clsx(variants({ variant }), className))} {...props} />
  );
}
