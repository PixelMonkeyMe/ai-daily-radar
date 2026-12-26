// 保留现有函数路径，供已配置的诊断入口继续使用。
import { serve } from 'https://deno.land/std@0.168.0/http/server.ts'

const corsHeaders = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Headers': 'authorization, x-client-info, apikey, content-type',
}

serve(async (req) => {
  if (req.method === 'OPTIONS') return new Response('ok', { headers: corsHeaders })

  try {
    const apiKey = Deno.env.get('DEEPSEEK_API_KEY')
    if (!apiKey) {
      return new Response(JSON.stringify({ success: false, error: 'DEEPSEEK_API_KEY secret not set' }), {
        headers: { ...corsHeaders, 'Content-Type': 'application/json' },
        status: 500,
      })
    }

    const resp = await fetch('https://api.deepseek.com/v1/chat/completions', {
      method: 'POST',
      headers: {
        'Authorization': `Bearer ${apiKey}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        model: 'deepseek-flash',
        messages: [{ role: 'user', content: '请回复OK' }],
        max_tokens: 16,
        thinking: { type: "disabled" },
      }),
    })

    const data = await resp.json()
    if (resp.ok && data.choices?.[0]?.message?.content) {
      return new Response(JSON.stringify({
        success: true,
        message: 'DEEPSEEK_API_KEY works',
        response: data.choices[0].message?.content,
        httpStatus: resp.status,
      }), { headers: { ...corsHeaders, 'Content-Type': 'application/json' } })
    } else {
      return new Response(JSON.stringify({
        success: false,
        error: 'DeepSeek API error',
        status: resp.status,
      }), { headers: { ...corsHeaders, 'Content-Type': 'application/json' }, status: resp.status })
    }
  } catch (e) {
    return new Response(JSON.stringify({ success: false, error: e.message }), {
      headers: { ...corsHeaders, 'Content-Type': 'application/json' },
      status: 500,
    })
  }
})
