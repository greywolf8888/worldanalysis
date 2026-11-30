/** Pure business-observation guard. No IO, credentials, claims, or cloud actions.
 * A complete=true fixture is NOT evidence; live callers must collect a real,
 * complete, fresh normal-UI directory inventory before using this validator.
 */
export function createTargetOccupancyGuard() {
  const version = '20261117.3';
  function key(name) {
    if (typeof name !== 'string' || !name) throw Error('ROOT_NAME_REQUIRED');
    const normalized = name.normalize('NFKC');
    // Full non-ASCII casefold is not assumed to equal JavaScript lowercasing.
    // Fail closed for cased Unicode outside ASCII; Chinese/uncased text is fine.
    for (const c of normalized) if (c.codePointAt(0) > 127 && c.toLowerCase() !== c.toUpperCase())
      throw Error('UNSUPPORTED_NON_ASCII_CASE_MAPPING');
    return normalized.toLowerCase();
  }
  function check(inventory, destination, roots, now = Date.now()) {
    try {
      if (!inventory || inventory.schema !== 'wangzjk-target-occupancy.v1' ||
          inventory.complete !== true || inventory.includes_files !== true ||
          !['normal_ui_dom','normal_ui_read_response'].includes(inventory.evidence_class) ||
          inventory.page_url !== 'https://pan.baidu.com/disk/main' ||
          inventory.account_ref !== 'pan-current-authorized-account' ||
          inventory.destination !== destination || !Array.isArray(inventory.children) ||
          !Number.isSafeInteger(inventory.total_children) || inventory.total_children < 0 ||
          inventory.total_children > 100000 || inventory.children.length !== inventory.total_children)
        return {allow:false, reason:'COMPLETE_TARGET_OCCUPANCY_REQUIRED'};
      const at = Date.parse(inventory.observed_at), age = now - at;
      const maximumAge=inventory.freshness_limit_ms===undefined?30000:inventory.freshness_limit_ms===10000?10000:null;
      if (maximumAge===null||!Number.isFinite(at) || !Number.isFinite(now) || age < 0 || age > maximumAge)
        return {allow:false, reason:'FRESH_TARGET_OCCUPANCY_REQUIRED'};
      if(inventory.evidence_class==='normal_ui_read_response') {
        const c=inventory.coverage;
        if(!c||c.kind!=='normal_ui_list_pagination'||c.all_types!==true||c.directory!==destination||
          typeof c.document_id!=='string'||!c.document_id||!Number.isSafeInteger(c.page_size)||c.page_size<1||c.page_size>10000||
          !Number.isSafeInteger(c.page_count)||c.page_count<1||c.page_count>1000||c.returned_count!==inventory.total_children||
          !Array.isArray(c.pages)||c.pages.length!==c.page_count)return {allow:false,reason:'EXACT_PAGINATION_COVERAGE_REQUIRED'};
        let sum=0,oldest=Infinity,previous=-Infinity;
        for(let n=0;n<c.pages.length;n++) {
          const p=c.pages[n],request=Date.parse(p?.request_started_at),response=Date.parse(p?.response_observed_at);
          if(!p||p.page!==n+1||!Number.isSafeInteger(p.count)||p.count<0||p.count>c.page_size||p.http_status!==200||p.errno!==0||
            ![null,true,false].includes(p.has_more)||!Number.isFinite(request)||!Number.isFinite(response)||request>response||response>now||
            now-request>30000||request<previous||(n<c.pages.length-1&&(p.count!==c.page_size||p.has_more===false)))
            return {allow:false,reason:'INVALID_PAGINATION_COVERAGE'};
          previous=request;oldest=Math.min(oldest,request);sum+=p.count;
        }
        const last=c.pages.at(-1);
        if(sum!==inventory.total_children||oldest!==at||
          !((c.terminal==='short_page'&&last.count<c.page_size&&last.has_more!==true)||
            (c.terminal==='explicit_no_more'&&last.has_more===false)))return {allow:false,reason:'TERMINAL_PAGINATION_REQUIRED'};
      }
      const ids = new Set(), occupied = new Set();
      for (const row of inventory.children) {
        if (!row || typeof row.target_id !== 'string' || !row.target_id || ids.has(row.target_id) ||
            typeof row.name !== 'string' || !row.name || (row.name.includes('/') || row.name.includes(String.fromCharCode(92))) ||
            typeof row.is_dir !== 'boolean' || !Number.isSafeInteger(row.size) || row.size < 0)
          return {allow:false, reason:'EXACT_TARGET_CHILDREN_REQUIRED'};
        ids.add(row.target_id); occupied.add(key(row.name));
      }
      if (!Array.isArray(roots) || !roots.length) return {allow:false, reason:'ROOT_SELECTION_REQUIRED'};
      const requested = roots.map(row => key(row.name));
      if (new Set(requested).size !== requested.length) return {allow:false, reason:'ROOT_NAME_COLLISION'};
      if (requested.some(name => occupied.has(name))) return {allow:false, reason:'TARGET_NAME_COLLISION'};
      return {allow:true, reason:'FRESH_COMPLETE_TARGET_OCCUPANCY'};
    } catch { return {allow:false, reason:'UNSUPPORTED_NAME_OR_INVENTORY'}; }
  }
  return Object.freeze({version, key, check});
}
