import { useEffect, useState } from "react";

// One second per event at 1× keeps even millisecond-long runs inspectable.
export function useReplay(total: number) {
  const [position, setPosition] = useState<number>();
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const count = Math.min(position ?? total, total);
  const atEnd = count === total;
  useEffect(() => {
    if (!playing || atEnd) return;
    const timer = window.setTimeout(() => {
      setPosition(count + 1);
      if (count + 1 === total) setPlaying(false);
    }, 1000 / speed);
    return () => clearTimeout(timer);
  }, [playing, count, total, atEnd, speed]);

  function seek(next: number) {
    setPlaying(false);
    setPosition(Math.min(total, Math.max(1, next)));
  }
  function toggle() {
    if (total < 2) return;
    if (atEnd) setPosition(1);
    setPlaying(!playing);
  }
  return { count, atEnd, playing, speed, seek, toggle, setSpeed };
}
