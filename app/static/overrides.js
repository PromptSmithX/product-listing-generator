export function normalizeProductType(value) {
  return String(value ?? '').trim() || 'Auto';
}

export function isAutoProductType(value) {
  return normalizeProductType(value).toLowerCase() === 'auto';
}

export function computeProductPatch(product, toolbar) {
  const patch = {};
  if (toolbar.profile_id && toolbar.profile_id !== product.profile_id) {
    patch.profile_id = toolbar.profile_id;
  }
  if (toolbar.language && toolbar.language !== product.language) {
    patch.language = toolbar.language;
  }
  const toolbarType = normalizeProductType(toolbar.product_type);
  const productType = normalizeProductType(product.product_type);
  if (!isAutoProductType(toolbarType) && toolbarType !== productType) {
    patch.product_type = toolbarType;
  }
  return patch;
}

export function planGenerateOverrides(candidates, toolbar) {
  const normalizedToolbar = {
    profile_id: toolbar.profile_id,
    language: toolbar.language,
    product_type: normalizeProductType(toolbar.product_type),
  };
  const items = [];
  const changedFields = new Set();
  let hasProductTypeOverride = false;
  for (const product of candidates) {
    const patch = computeProductPatch(product, normalizedToolbar);
    const keys = Object.keys(patch);
    if (keys.length) {
      items.push({ product, patch });
      keys.forEach((key) => changedFields.add(key));
      if ('product_type' in patch) hasProductTypeOverride = true;
    }
  }
  return {
    items,
    changedFields: [...changedFields],
    defaultChecked: hasProductTypeOverride,
  };
}
