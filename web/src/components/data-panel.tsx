import { type ReactNode, useId } from "react";
import styles from "./components.module.css";

type Props = {
  readonly title: string;

  readonly level?: 2 | 3;

  readonly state?: ReactNode;

  readonly old?: boolean;
  readonly actions?: ReactNode;
  readonly children: ReactNode;
};

export function DataPanel({ title, level = 2, state, old = false, actions, children }: Props) {
  const id = useId();
  const Heading = level === 2 ? "h2" : "h3";
  return (
    <section className={styles.panel} aria-labelledby={id} data-old={old ? "true" : undefined}>
      <header className={styles.panelHead}>
        <div className={styles.panelName}>
          <Heading id={id} className={styles.panelTitle}>
            {title}
          </Heading>
          {state}
        </div>
        {actions ? <div>{actions}</div> : null}
      </header>
      {children}
    </section>
  );
}
