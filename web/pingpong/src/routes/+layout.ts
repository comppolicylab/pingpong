import { redirect } from '@sveltejs/kit';
import * as api from '#lib/api.ts';
import { hasAnonymousSessionToken, setAnonymousShareToken } from '#lib/stores/anonymous.ts';
import { OPEN_ACCESS_PATH_PREFIX } from '#lib/stores/openAccess.ts';
import type { LayoutLoad } from './$types';
const LOGIN = '/login';
const HOME = '/';
const ONBOARDING = '/onboarding';
const TERMS = '/terms';
const ABOUT = '/about';
const PRIVACY = '/privacy';
const PRIVACY_POLICY = '/privacy-policy';
const LOGOUT = '/logout';
const LTI_REGISTER = '/lti/register';
const LTI_INACTIVE = '/lti/inactive';
const LTI_NO_ROLE = '/lti/no-role';
const NO_GROUP = '/lti/no-group';
const SETUP = '/lti/setup';
const LTI_DEEP_LINK = '/lti/deep-link';
const LTI_ASSISTANT_UNAVAILABLE = '/lti/assistant-unavailable';

export const ssr = false;

/**
 * Load the current user and redirect if they are not logged in.
 */
export const load: LayoutLoad = async ({ fetch, url }) => {
	if (url.pathname.startsWith(OPEN_ACCESS_PATH_PREFIX)) {
		const me: api.SessionState & api.BaseResponse = {
			$status: 200,
			status: 'anonymous',
			error: null,
			token: null,
			user: null,
			profile: null,
			agreement_id: null
		};
		return {
			isOpenAccess: true,
			isPublicPage: true,
			isLTIRegister: false,
			needsOnboarding: false,
			needsAgreements: false,
			doNotShowSidebar: true,
			forceShowSidebarButton: false,
			forceCollapsedLayout: false,
			openAllLinksInNewTab: true,
			logoIsClickable: false,
			showSidebarItems: false,
			me,
			authed: false,
			classes: [],
			threads: [],
			admin: {
				canCreateInstitution: false,
				canCreateClass: [],
				isRootAdmin: false,
				showAdminPage: false
			},
			modelInfo: [],
			shareToken: null,
			isSharedAssistantPage: false,
			isSharedThreadPage: false,
			simpleView: false,
			disagreementProjectView: false,
			statusComponents: {},
			hasNonComponentIncidents: false,
			isAnonymous: true
		};
	}

	// Check if we have a share token in the URL.
	// If so, we will allow access to the page without authentication.
	const t = url.searchParams.get('share_token');
	if (t) {
		setAnonymousShareToken(t);
	}

	// Check if we have an LTI session token in the URL.
	const ltiSession = url.searchParams.get('lti_session');

	if (url.pathname === LTI_INACTIVE) {
		api.clearLTISessionToken();
	} else if (ltiSession) {
		// Store the LTI session token if present.
		api.setLTISessionToken(ltiSession);
	}

	// Check if we're in an LTI context (either from URL param or stored token)
	const isLTIContext = !!ltiSession || api.hasLTISessionToken();

	// Helper to append lti_session to redirect URLs during SSR.
	// This ensures the token is preserved across redirects before client hydration.
	const buildRedirect = (path: string) => {
		if (ltiSession) {
			const separator = path.includes('?') ? '&' : '?';
			return `${path}${separator}lti_session=${encodeURIComponent(ltiSession)}`;
		}
		return path;
	};

	// Fetch the current user.
	// If the request itself fails (network, CORS, etc), convert it to an error response shape.
	const me = await api
		.me(fetch)
		.then((response) => api.expandResponse(response))
		.catch((err: unknown) => ({
			$status: 503,
			error: { detail: err instanceof Error ? err.message : 'An unknown error occurred.' },
			data: null
		}));

	// If we can't even load `me` then the server is probably down.
	// Redirect to the login page if we're not already there, just
	// in case that will work. Otherwise, just show the error.
	if (me.error && url.pathname !== LOGIN) {
		redirect(302, LOGIN);
	}

	const meData: api.SessionState & api.BaseResponse = me.data ?? {
		$status: me.$status || 500,
		status: 'error',
		error: `Error reaching the server: ${me.error?.detail || 'An unknown error occurred.'}`,
		token: null,
		user: null,
		profile: null,
		agreement_id: null
	};

	const authed = meData.status === 'valid';
	const isAnonymous = meData.status === 'anonymous';
	const hasAuthenticatedContext = authed || isLTIContext;
	const needsOnboarding = !!meData.user && (!meData.user.first_name || !meData.user.last_name);
	const needsAgreements = meData.agreement_id !== null;
	const isEmbedded = typeof window !== 'undefined' && window.self !== window.top;
	const isLTIRegister = url.pathname === LTI_REGISTER;
	let doNotShowSidebar = false;
	const forceShowSidebarButton = hasAuthenticatedContext;
	const forceCollapsedLayout = hasAuthenticatedContext;
	let openAllLinksInNewTab = isEmbedded && !isLTIContext;
	let logoIsClickable = true;
	const showSidebarItems = true;

	// If the page is public, don't redirect to the login page.
	let isPublicPage = false;

	// Check if the url has format /group/[classId]/shared/assistant/[assistantId]
	const sharedAssistantPattern = /\/group\/(\d+)\/shared\/assistant\/(\d+)/;
	const sharedThreadPattern = /\/group\/(\d+)\/shared\/thread\/(\d+)/;
	const isSharedAssistantPage = sharedAssistantPattern.test(url.pathname);
	const isSharedThreadPage = sharedThreadPattern.test(url.pathname);

	const requestedView = url.searchParams.get('view');
	const sharedPageCanUseSimpleView = isSharedAssistantPage || isSharedThreadPage;
	const disagreementProjectView =
		sharedPageCanUseSimpleView && requestedView === 'disagreementproject';
	const isLTIAssistantLaunch =
		isLTIContext &&
		((/^\/group\/\d+\/?$/.test(url.pathname) && !!url.searchParams.get('assistant')) ||
			/^\/group\/\d+\/thread\/\d+\/?$/.test(url.pathname));
	const simpleView =
		(sharedPageCanUseSimpleView && (requestedView === 'simple' || disagreementProjectView)) ||
		(isLTIAssistantLaunch && requestedView === 'simple');

	if (url.pathname === LOGIN) {
		// If the user is logged in, go to the forward page.
		if (authed) {
			const destination = url.searchParams.get('forward') || HOME;
			redirect(302, destination);
		}
	} else {
		if (
			url.pathname === LTI_REGISTER ||
			url.pathname === LTI_INACTIVE ||
			url.pathname === LTI_NO_ROLE
		) {
			isPublicPage = true;
			openAllLinksInNewTab = true;
			logoIsClickable = false;
			if (isLTIRegister) {
				doNotShowSidebar = true;
			}
		} else if (
			url.pathname === NO_GROUP ||
			url.pathname.startsWith(SETUP) ||
			url.pathname === LTI_DEEP_LINK ||
			url.pathname === LTI_ASSISTANT_UNAVAILABLE
		) {
			doNotShowSidebar = true;
			logoIsClickable = false;
		} else if (new Set([ABOUT, PRIVACY, PRIVACY_POLICY, HOME]).has(url.pathname) && !authed) {
			isPublicPage = true;
			if (url.pathname === HOME) {
				// If the user is not logged in and tries to access the root path, go to the About page.
				redirect(302, ABOUT);
			}
		} else if (
			!authed &&
			((t && isSharedAssistantPage) || (hasAnonymousSessionToken() && isSharedThreadPage))
		) {
			// If the user is not logged in and the URL has a share token,
			// allow access to the shared assistant or thread page.
			// doNotShowSidebar = true;
		} else if (!authed && url.pathname !== LOGOUT) {
			const destination = encodeURIComponent(`${url.pathname}${url.search}`);
			redirect(302, buildRedirect(`${LOGIN}?forward=${destination}`));
		} else {
			if ((needsAgreements && url.pathname === TERMS) || url.pathname === LOGOUT) {
				// If the user is logged in and tries to access the logout or terms page, don't show the sidebar.
				doNotShowSidebar = true;
			} else if (
				needsAgreements &&
				url.pathname !== TERMS &&
				url.pathname !== PRIVACY &&
				url.pathname !== PRIVACY_POLICY
			) {
				// If the user is logged in and hasn't agreed to the terms, redirect them to the terms page. Exclude the privacy policy page.
				doNotShowSidebar = true;
				const destination = encodeURIComponent(`${url.pathname}${url.search}`);
				redirect(302, buildRedirect(`${TERMS}?forward=${destination}&id=${meData.agreement_id}`));
			} else if (!needsAgreements && url.pathname === TERMS) {
				// Just in case someone tries to go to the terms page when they don't need to.
				const destination = url.searchParams.get('forward') || HOME;
				redirect(302, destination);
			} else if (needsOnboarding && url.pathname !== ONBOARDING) {
				const destination = encodeURIComponent(`${url.pathname}${url.search}`);
				redirect(302, buildRedirect(`${ONBOARDING}?forward=${destination}`));
			} else if (!needsOnboarding && url.pathname === ONBOARDING) {
				// Just in case someone tries to go to the onboarding page when they don't need to.
				const destination = url.searchParams.get('forward') || HOME;
				redirect(302, destination);
			}
		}
	}

	let classes: api.Class[] = [];
	let threads: api.Thread[] = [];
	let institutions: api.Institution[] = [];
	let canCreateInstitution = false;
	let isRootAdmin = false;
	let modelInfo: api.AssistantModelLite[] = [];
	let grantResults;
	if (authed) {
		[classes, threads, grantResults, institutions, modelInfo] = await Promise.all([
			api
				.getMyClasses(fetch)
				.then(api.explodeResponse)
				.then((c) => c.classes),
			api.getRecentThreads(fetch).then((t) => t.threads),
			api
				.grants(fetch, {
					canCreateInstitution: {
						target_type: 'root',
						target_id: 0,
						relation: 'can_create_institution'
					},
					isRootAdmin: {
						target_type: 'root',
						target_id: 0,
						relation: 'admin'
					}
				})
				.then((g) => g),
			api
				.getInstitutions(fetch, 'can_create_class')
				.then(api.explodeResponse)
				.then((i) => i.institutions),
			api
				.getModelsLite(fetch)
				.then(api.explodeResponse)
				.then((m) => m.models)
		]);
		canCreateInstitution = grantResults.canCreateInstitution;
		isRootAdmin = grantResults.isRootAdmin;
	}

	const admin = {
		canCreateInstitution,
		canCreateClass: institutions,
		isRootAdmin,
		showAdminPage: authed && (canCreateInstitution || institutions.length > 0)
	};

	let hasNonComponentIncidents = false;

	const componentIncidents: Record<string, Record<string, api.StatusComponentUpdate>> = {};

	try {
		const statusResponse = await fetch(
			'https://q559jtpt3rsz.statuspage.io/api/v2/incidents/unresolved.json'
		);
		if (statusResponse.ok) {
			const statusJson = (await statusResponse.json()) as {
				incidents?: Array<{
					id: string;
					name: string;
					status: string;
					updated_at?: string | null;
					shortlink?: string | null;
					impact?: string | null;
					incident_updates?: Array<{
						id: string;
						status: string;
						body: string;
						created_at?: string | null;
						updated_at?: string | null;
						display_at?: string | null;
						affected_components?: Array<{
							code: string;
						}>;
					}>;
					components?: Array<{
						group_id: string | null;
					}>;
				}>;
			};

			for (const incident of statusJson.incidents ?? []) {
				let affectedAny = false;
				let hasPingPongWebGroupComponent = false;
				for (const component of incident.components ?? []) {
					if (!component.group_id || component.group_id !== api.STATUS_COMPONENT_GROUP_ID) {
						continue;
					}
					hasPingPongWebGroupComponent = true;
				}

				for (const update of incident.incident_updates ?? []) {
					const affected = update.affected_components ?? [];
					const timestampSource =
						update.display_at ??
						update.updated_at ??
						update.created_at ??
						incident.updated_at ??
						null;
					const timestamp = timestampSource ? Date.parse(timestampSource) : Number.NaN;

					for (const component of affected) {
						if (!Object.values(api.STATUS_COMPONENT_IDS).includes(component.code)) {
							continue;
						}
						affectedAny = true;

						if (!componentIncidents[component.code]) {
							componentIncidents[component.code] = {};
						}

						const existing = componentIncidents[component.code][incident.id];
						const existingTimestamp = existing?.updatedAt
							? Date.parse(existing.updatedAt)
							: Number.NaN;
						const hasTimestamp = !Number.isNaN(timestamp);
						const shouldReplace =
							!existing ||
							(hasTimestamp && (Number.isNaN(existingTimestamp) || existingTimestamp < timestamp));

						if (!shouldReplace) {
							continue;
						}

						componentIncidents[component.code][incident.id] = {
							incidentId: incident.id,
							incidentName: incident.name,
							incidentStatus: incident.status,
							updateStatus: update.status,
							body: update.body,
							updatedAt: timestampSource,
							shortlink: incident.shortlink ?? null,
							impact: incident.impact ?? null
						};
					}
				}
				if (!affectedAny && hasPingPongWebGroupComponent) {
					hasNonComponentIncidents = true;
				}
			}
		}
	} catch (err) {
		console.error('Failed to load status page incidents', err);
	}

	const statusComponents: Record<string, api.StatusComponentUpdate[]> = {};
	for (const [componentCode, incidents] of Object.entries(componentIncidents)) {
		statusComponents[componentCode] = Object.values(incidents).sort((a, b) => {
			const timeA = a.updatedAt ? Date.parse(a.updatedAt) : 0;
			const timeB = b.updatedAt ? Date.parse(b.updatedAt) : 0;
			return timeB - timeA;
		});
	}

	return {
		isPublicPage,
		isLTIRegister,
		needsOnboarding,
		needsAgreements,
		doNotShowSidebar,
		forceShowSidebarButton,
		forceCollapsedLayout,
		openAllLinksInNewTab,
		logoIsClickable,
		showSidebarItems,
		me: meData,
		authed,
		classes,
		threads,
		admin,
		modelInfo,
		shareToken: t,
		isSharedAssistantPage,
		isSharedThreadPage,
		simpleView,
		disagreementProjectView,
		statusComponents,
		hasNonComponentIncidents,
		isAnonymous,
		isOpenAccess: false
	};
};
