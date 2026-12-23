import { navigating as navigatingState, page as pageState } from '$app/state';
import { toStore } from 'svelte/store';

// Legacy-mode components can't react to `$app/state` inside `$:`, so expose it as stores.
export const page = toStore(() => ({
	data: pageState.data,
	error: pageState.error,
	form: pageState.form,
	params: pageState.params,
	route: pageState.route,
	state: pageState.state,
	status: pageState.status,
	url: pageState.url
}));

export const navigating = toStore(() => (navigatingState.type ? navigatingState : null));
