import { createClient } from 'https://esm.sh/@supabase/supabase-js@2'

const corsHeaders = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'authorization, x-client-info, apikey, content-type',
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
}

Deno.serve(async (req) => {
  // Handle CORS preflight
  if (req.method === 'OPTIONS') {
    return new Response('ok', { headers: corsHeaders })
  }

  const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), {
    status,
    headers: { ...corsHeaders, 'Content-Type': 'application/json' },
  })
  if (req.method !== 'POST') return json({ success: false, error: '请求方法不受支持' }, 405)

  // 前置 JWT 鉴权（在读取 DB/缓存/LLM 之前）
  const authHeader = req.headers.get('Authorization')
  const token = authHeader && authHeader.startsWith('Bearer ') ? authHeader.slice(7).trim() : ''
  if (!token) {
    return json({ success: false, error: 'Unauthorized: 请先登录' }, 401)
  }

  try {
    const supabaseUrl = Deno.env.get('SUPABASE_URL')!
    const supabaseKey = Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!
    const apiKey = Deno.env.get('DEEPSEEK_API_KEY')?.trim() || Deno.env.get('deepseek_api_key')?.trim()
    const modelName = 'deepseek-flash'
    const supabase = createClient(supabaseUrl, supabaseKey)

    const { data: userData, error: authError } = await supabase.auth.getUser(token)
    if (authError || !userData?.user) {
      return json({ success: false, error: 'Unauthorized: 请先登录' }, 401)
    }

    const input = await req.json().catch(() => null)
    const { start_date, end_date } = input ?? {}
    const isDate = (value: unknown) => {
      if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false
      const date = new Date(value + 'T00:00:00Z')
      return Number.isFinite(date.valueOf()) && date.toISOString().slice(0, 10) === value
    }
    if (!isDate(start_date) || !isDate(end_date) || start_date > end_date) {
      return json({ success: false, error: '请选择有效的日期范围' }, 400)
    }
    if ((Date.parse(end_date + 'T00:00:00Z') - Date.parse(start_date + 'T00:00:00Z')) / 86400000 > 120) {
      return json({ success: false, error: '日期范围不能超过 120 天' }, 400)
    }

    const limit = 100
    const { data: rows, error } = await supabase
      .from('items')
      .select('title, source, date, importance, url')
      .gte('date', start_date)
      .lte('date', end_date)
      .order('importance', { ascending: false })
      .order('date', { ascending: false })
      .order('url', { ascending: true })
      .limit(limit + 1)

    if (error) throw new Error('读取分析数据失败：' + error.code)
    const items = (rows ?? []).slice(0, limit)
    const coverage = { analyzed_count: items.length, truncated: (rows ?? []).length > limit }
    if (!items.length) {
      return json({ success: true, data: null, message: '该时段暂无数据', ...coverage })
    }

    const cacheKey = `v2_${modelName}_${start_date}_${end_date}_${coverage.analyzed_count}_${coverage.truncated}`
    const { data: cached, error: cacheError } = await supabase
      .from('analysis_cache')
      .select('result')
      .eq('cache_key', cacheKey)
      .gte('expires_at', new Date().toISOString())
      .maybeSingle()
    if (cacheError) console.warn('analyze-range cache read:', cacheError.code)
    if (cached) return json({ success: true, data: cached.result, cached: true, ...coverage })

    // Prepare data for AI analysis
    const itemsSummary = items.map((item: any) => ({
      title: item.title,
      source: item.source,
      date: item.date,
      importance: item.importance,
      url: item.url,
    }))

    const prompt = `你是一位 AI 行业分析师。请分析 ${start_date} 至 ${end_date} 期间的 AI 日报数据，生成以下内容：

## 今日总览
用 2-3 句话概述这段时间 AI 领域的整体趋势和动态。

## 核心结论
提炼 3-5 条关键洞察，每条用一句话概括。

## 重点关注
列出最值得关注的 3-5 个项目/文章/动态，简要说明为什么值得关注。

## 对行业的作用
分析这些动态对智慧交通、消防、建筑等行业的潜在影响和机会。

## 风险提示
指出需要注意的风险点或不确定性。

以下是数据（按重要性排序）：
${JSON.stringify(itemsSummary, null, 2)}

请用中文回答，格式清晰，重点突出。`

    if (!apiKey) throw new Error('DEEPSEEK_API_KEY not configured')
    const apiResponse = await fetch('https://api.deepseek.com/v1/chat/completions', {
      method: 'POST',
      signal: AbortSignal.timeout(50000),
      headers: {
        'Authorization': `Bearer ${apiKey}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        model: modelName,
        messages: [{ role: 'user', content: prompt }],
        thinking: { type: 'disabled' },
      }),
    })
    if (!apiResponse.ok) throw new Error(`DeepSeek API HTTP ${apiResponse.status}`)

    const apiData = await apiResponse.json()
    const analysis = apiData.choices?.[0]?.message?.content
    if (typeof analysis !== 'string' || !analysis.trim()) throw new Error('模型返回空结果')

    // Cache the result (24 hours)
    const expiresAt = new Date()
    expiresAt.setHours(expiresAt.getHours() + 24)

    const { error: cacheWriteError } = await supabase.from('analysis_cache').upsert({
      cache_key: cacheKey,
      start_date,
      end_date,
      result: analysis,
      expires_at: expiresAt.toISOString(),
      created_at: new Date().toISOString(),
    }, { onConflict: 'cache_key' })

    if (cacheWriteError) console.warn('analyze-range cache write:', cacheWriteError.code)
    return json({ success: true, data: analysis, cached: false, ...coverage })
  } catch (error) {
    console.error('analyze-range:', error instanceof Error ? error.message : 'unexpected error')
    return json({ success: false, error: 'AI 分析暂时不可用，请稍后重试' }, 502)
  }
})
