/** Shared Workbench / Studio shell width — scales on ultra-wide without huge side gutters. */
export const STUDIO_SHELL_MAX = "max-w-[min(100%,118rem)]";

export const STUDIO_SHELL_PX = "px-[clamp(1rem,2.5vw,3.5rem)]";

export const STUDIO_SHELL_INNER = `mx-auto w-full min-w-0 ${STUDIO_SHELL_MAX} ${STUDIO_SHELL_PX}`;

/** Cancel parent horizontal padding for edge-to-edge bands inside the shell. */
export const STUDIO_SHELL_BLEED_X = "-mx-[clamp(1rem,2.5vw,3.5rem)]";
