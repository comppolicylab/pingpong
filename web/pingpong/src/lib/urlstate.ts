import { goto } from '$app/navigation';
import { match } from '$app/paths';
import { page } from '#lib/stores/page.ts';
import { get } from 'svelte/store';

/**
 * Store a value in the URL search params
 */
export const updateSearch = async (key: string, value: string) => {
	const $page = get(page);
	const searchParams = new URLSearchParams($page.url.searchParams.toString());
	searchParams.set(key, value);
	// eslint-disable-next-line svelte/no-navigation-without-resolve
	await goto(`?${searchParams.toString()}`);
};

/**
 * Get the `forward` destination, or the home page if it isn't a route in this app.
 */
export const getForwardDestination = async () => {
	const forward = get(page).url.searchParams.get('forward');
	const route = forward && (await match(forward).catch(() => null));
	return route ? forward : '/';
};

/**
 * Get the value of an input element from an event target.
 */
export const getValue = (el: EventTarget | null) => {
	if (!el) {
		return '';
	}
	if ((el as HTMLInputElement).value) {
		return (el as HTMLInputElement).value;
	}
	return '';
};
