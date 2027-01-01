import { createClient } from 'https://esm.sh/@supabase/supabase-js@2'

const corsHeaders = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'authorization, x-client-info, apikey, content-type',
}

Deno.serve(async (req) => {
  // Handle CORS preflight
  if (req.method === 'OPTIONS') {
    return new Response('ok', { headers: corsHeaders })
  }

  // JWT 鉴权
  const authHeader = req.headers.get('Authorization')
  const token = authHeader && authHeader.startsWith('Bearer ') ? authHeader.slice(7).trim() : ''
  if (!token) {
    return new Response(JSON.stringify({ success: false, error: 'Unauthorized: 请先登录' }), {
      status: 401,
      headers: { ...corsHeaders, 'Content-Type': 'application/json' },
    })
  }

  try {
    const { start_date, end_date, model } = await req.json()

    if (!start_date || !end_date) {
      return new Response(JSON.stringify({ success: false, error: 'start_date and end_date are required' }), {
        status: 400,
        headers: { ...corsHeaders, 'Content-Type': 'application/json' },
      })
    }

    // 日期参数校验：格式、顺序、跨度上限（UTC 日期差 <= 120 天）
    const datePattern = /^\d{4}-\d{2}-\d{2}$/
    if (!datePattern.test(start_date) || !datePattern.test(end_date)) {
      return new Response(JSON.stringify({ success: false, error: '日期格式必须为 YYYY-MM-DD' }), {
        status: 400,
        headers: { ...corsHeaders, 'Content-Type': 'application/json' },
      })
    }
    if (start_date > end_date) {
      return new Response(JSON.stringify({ success: false, error: 'start_date 不能晚于 end_date' }), {
        status: 400,
        headers: { ...corsHeaders, 'Content-Type': 'application/json' },
      })
    }
    const startMs = Date.parse(`${start_date}T00:00:00Z`)
    const endMs = Date.parse(`${end_date}T00:00:00Z`)
    if (Number.isNaN(startMs) || Number.isNaN(endMs)) {
      return new Response(JSON.stringify({ success: false, error: '日期无效' }), {
        status: 400,
        headers: { ...corsHeaders, 'Content-Type': 'application/json' },
      })
    }
    const spanDays = Math.round((endMs - startMs) / 86400000)
    if (spanDays > 120) {
      return new Response(JSON.stringify({ success: false, error: '日期跨度不能超过 120 天' }), {
        status: 400,
        headers: { ...corsHeaders, 'Content-Type': 'application/json' },
      })
    }

    const supabaseUrl = Deno.env.get('SUPABASE_URL')!
    const supabaseKey = Deno.env.get('SUPABASE_SERVICE_ROLE_KEY')!
    const deepseekApiKey = Deno.env.get('deepseek_api_key') || Deno.env.get('DEEPSEEK_API_KEY') || ''
    const qwenApiKey = Deno.env.get('qwen_api_key') || ''

    // 模型选择：默认 deepseek，支持 qwen 回退
    const useModel = model || 'deepseek'

    const supabase = createClient(supabaseUrl, supabaseKey)

    // 校验用户 JWT
    const { data: userData, error: authError } = await supabase.auth.getUser(token)
    if (authError || !userData?.user) {
      return new Response(JSON.stringify({ success: false, error: 'Unauthorized: 请先登录' }), {
        status: 401,
        headers: { ...corsHeaders, 'Content-Type': 'application/json' },
      })
    }

    // Check cache first (cache_key 包含模型标识，避免模型切换后命中旧缓存)
    const cacheKey = `${useModel}_${start_date}_${end_date}`
    const { data: cached } = await supabase
      .from('analysis_cache')
      .select('*')
      .eq('cache_key', cacheKey)
      .gte('expires_at', new Date().toISOString())
      .single()

    if (cached) {
      return new Response(JSON.stringify({ success: true, data: cached.result, cached: true }), {
        headers: { ...corsHeaders, 'Content-Type': 'application/json' },
      })
    }

    // Query items from the date range
    const { data: items, error } = await supabase
      .from('items')
      .select('*')
      .gte('date', start_date)
      .lte('date', end_date)
      .order('importance', { ascending: false })
      .limit(100)

    if (error) throw error
    if (!items || items.length === 0) {
      return new Response(JSON.stringify({ success: true, data: null, message: '该时段暂无数据' }), {
        headers: { ...corsHeaders, 'Content-Type': 'application/json' },
      })
    }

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

    // Call AI API (DeepSeek 默认，Qwen 可选回退)
    let apiResponse: Response
    if (useModel === 'qwen') {
      if (!qwenApiKey) throw new Error('qwen_api_key not configured')
      apiResponse = await fetch('https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions', {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${qwenApiKey}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          model: 'qwen-plus',
          messages: [{ role: 'user', content: prompt }],
          max_tokens: 2000,
        }),
      })
      if (!apiResponse.ok) {
        const errText = await apiResponse.text()
        throw new Error(`Qwen API error: ${apiResponse.status} - ${errText}`)
      }
    } else {
      if (!deepseekApiKey) throw new Error('deepseek_api_key not configured')
      apiResponse = await fetch('https://api.deepseek.com/v1/chat/completions', {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${deepseekApiKey}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          model: 'deepseek-flash',
          messages: [{ role: 'user', content: prompt }],
        }),
      })
      if (!apiResponse.ok) {
        const errText = await apiResponse.text()
        throw new Error(`DeepSeek API error: ${apiResponse.status} - ${errText}`)
      }
    }

    const apiData = await apiResponse.json()
    const analysis = apiData.choices[0].message.content

    // Cache the result (24 hours)
    const expiresAt = new Date()
    expiresAt.setHours(expiresAt.getHours() + 24)

    await supabase.from('analysis_cache').upsert({
      cache_key: cacheKey,
      start_date,
      end_date,
      result: analysis,
      expires_at: expiresAt.toISOString(),
      created_at: new Date().toISOString(),
    }, { onConflict: 'cache_key' })

    return new Response(JSON.stringify({ success: true, data: analysis, cached: false }), {
      headers: { ...corsHeaders, 'Content-Type': 'application/json' },
    })

  } catch (error) {
    return new Response(JSON.stringify({ success: false, error: error.message }), {
      status: 500,
      headers: { ...corsHeaders, 'Content-Type': 'application/json' },
    })
  }
})
