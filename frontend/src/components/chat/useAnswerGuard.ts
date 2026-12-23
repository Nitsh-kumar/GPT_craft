import { useCallback, useEffect, useRef, useState, type MouseEvent, type RefObject } from 'react';

const WAIT_MS = 1000;
// Less than this is a hand that rests on the mouse, not a move to the button.
const MOVE_PX = 3;

// The last place of the mouse, known before a card appears under it.
let mouse: { x: number; y: number } | null = null;
if (typeof window !== 'undefined') {
  const follow = (e: PointerEvent) => {
    if (e.pointerType === 'mouse') mouse = { x: e.clientX, y: e.clientY };
  };
  window.addEventListener('pointermove', follow, { capture: true, passive: true });
  window.addEventListener('pointerdown', follow, { capture: true, passive: true });
}

/**
 * Keeps a click or key press that was meant for something else from deciding a
 * request that has just appeared. The buttons work after they have been in view
 * for a second, in a window that is in use. A mouse must also have moved since
 * then; touch has no such movement, so there only the wait applies.
 */
export function useAnswerGuard(buttons: RefObject<HTMLElement | null>) {
  const [isReady, setIsReady] = useState(false);
  const [wasRefused, setWasRefused] = useState(false);
  // Whether the press that leads to the next click began when it was allowed to.
  const guard = useRef({ ready: false, moved: false, pointerPress: false, keyPress: true });

  useEffect(() => {
    const element = buttons.current;
    if (!element) return;
    const state = guard.current;
    let start = mouse;
    let inView = false;
    let timer: number | undefined;

    const update = () => {
      if (state.ready) return;
      const isSeen = inView && document.visibilityState === 'visible' && document.hasFocus();
      if (isSeen && timer === undefined) {
        start = mouse;
        state.moved = false;
        timer = window.setTimeout(() => {
          state.ready = true;
          setIsReady(true);
        }, WAIT_MS);
      } else if (!isSeen) {
        window.clearTimeout(timer);
        timer = undefined;
      }
    };
    const onPointer = (e: PointerEvent) => {
      if (e.pointerType === 'mouse' && !state.moved && (!start || Math.hypot(e.clientX - start.x, e.clientY - start.y) >= MOVE_PX)) {
        state.moved = true;
        setWasRefused(false);
      }
      if (e.type === 'pointerdown') state.pointerPress = state.ready && (e.pointerType !== 'mouse' || state.moved);
    };
    const onKey = (e: KeyboardEvent) => {
      if ((e.key !== 'Enter' && e.key !== ' ') || !element.contains(e.target as Node)) return;
      if (e.repeat) e.preventDefault();
      else state.keyPress = state.ready;
    };

    const observer = new IntersectionObserver(
      (entries) => {
        inView = entries.at(-1)!.intersectionRatio >= 0.9;
        update();
      },
      { threshold: [0, 0.9, 1] }
    );
    observer.observe(element);
    document.addEventListener('visibilitychange', update);
    window.addEventListener('focus', update);
    window.addEventListener('blur', update);
    window.addEventListener('pointermove', onPointer, true);
    window.addEventListener('pointerdown', onPointer, true);
    window.addEventListener('keydown', onKey, true);
    return () => {
      window.clearTimeout(timer);
      observer.disconnect();
      document.removeEventListener('visibilitychange', update);
      window.removeEventListener('focus', update);
      window.removeEventListener('blur', update);
      window.removeEventListener('pointermove', onPointer, true);
      window.removeEventListener('pointerdown', onPointer, true);
      window.removeEventListener('keydown', onKey, true);
    };
  }, [buttons]);

  /** Call first in the click handler of every button that decides. */
  const mayAnswer = useCallback((click: MouseEvent) => {
    const state = guard.current;
    // Detail counts clicks in one place: 0 is a key or an assistive tool, 2 a double click.
    const allowed = state.ready && (click.detail === 0 ? state.keyPress : click.detail === 1 && state.pointerPress);
    state.pointerPress = false;
    state.keyPress = true;
    setWasRefused(!allowed);
    return allowed;
  }, []);

  return { isReady, wasRefused, mayAnswer };
}
