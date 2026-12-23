import type { AssistantModels } from '#lib/api.ts';
import { writable } from 'svelte/store';

/**
 * Store for the app menu open state.
 */
export const appMenuOpen = writable(false);
export const appMenuTransitionsEnabled = writable(true);

/**
 * Store for a big loading indicator over the main page.
 *
 * TODO(jnu): there could be race conditions with this shared store;
 * consider using a fancier counter-based system instead.
 */
export const loading = writable(false);

export const loadingMessage = writable('');

export const isFirefox = writable(false);

export function detectBrowser() {
	if (typeof window !== 'undefined') {
		isFirefox.set(navigator.userAgent.toLowerCase().includes('firefox'));
	}
}

export const modelsPromptsStore = writable<Record<number, AssistantModels>>({});
