using System;
using System.Collections.Generic;
using System.Globalization;
using System.Net;
using System.Reflection;
using System.Text;
using XUnity.AutoTranslator.Plugin.Core.Endpoints;
using XUnity.AutoTranslator.Plugin.Core.Endpoints.Http;
using XUnity.AutoTranslator.Plugin.Core.Web;

[assembly: AssemblyTitle("UL10nForgeTranslate")]
[assembly: AssemblyProduct("UL10nForgeTranslate")]
[assembly: AssemblyVersion("1.0.7.0")]
[assembly: AssemblyFileVersion("1.0.7.0")]

namespace UL10nForge.Endpoint
{
    /// <summary>
    /// Ultra-low-latency, multi-concurrent, natively batching XUnity.AutoTranslator endpoint for UL10nForge.
    /// Compiled for .NET 3.5 (v2.0.50727) so ONE binary works across BepInEx 5 Mono, BepInEx 6 IL2CPP, and MelonLoader.
    /// Replaces stock CustomTranslate's hardcoded MaxConcurrency=1 / MaxTranslationsPerRequest=1 bottleneck.
    /// </summary>
    public sealed class UL10nForgeTranslateEndpoint : HttpEndpoint
    {
        private string _endpoint = "";
        private string _friendlyName = "UL10nForge";
        private int _maxConcurrency = 8;
        private int _maxBatchSize = 12;
        private float _delaySeconds = 0.1f;

        public override string Id { get { return "UL10nForgeTranslate"; } }
        public override string FriendlyName { get { return _friendlyName; } }
        public override int MaxConcurrency { get { return _maxConcurrency; } }
        public override int MaxTranslationsPerRequest { get { return _maxBatchSize; } }

        public override void Initialize(IInitializationContext context)
        {
            _endpoint = context.GetOrCreateSetting("UL10nForge", "Url", "");
            if (string.IsNullOrEmpty(_endpoint))
            {
                _endpoint = context.GetOrCreateSetting("Custom", "Url", "");
            }
            if (string.IsNullOrEmpty(_endpoint))
            {
                throw new EndpointInitializationException("UL10nForgeTranslate requires [UL10nForge] Url.");
            }

            int conc = context.GetOrCreateSetting("UL10nForge", "MaxConcurrency", 8);
            _maxConcurrency = conc < 1 ? 1 : (conc > 20 ? 20 : conc);

            int batch = context.GetOrCreateSetting("UL10nForge", "MaxBatchSize", 12);
            _maxBatchSize = batch < 1 ? 1 : (batch > 20 ? 20 : batch);

            // XUnity's InitializationContext.SetTranslationDelay strictly enforces >= 0.1f
            float delay = context.GetOrCreateSetting("UL10nForge", "DelaySeconds", 0.1f);
            if (float.IsNaN(delay) || float.IsInfinity(delay) || delay < 0.1f) delay = 0.1f;
            if (delay > 1.0f) delay = 1.0f;
            _delaySeconds = delay;

            Uri uri;
            try
            {
                uri = new Uri(_endpoint);
            }
            catch (Exception ex)
            {
                throw new EndpointInitializationException("Invalid [UL10nForge] Url: " + ex.Message);
            }
            if (!string.Equals(uri.Scheme, Uri.UriSchemeHttp, StringComparison.OrdinalIgnoreCase)
                && !string.Equals(uri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase))
            {
                throw new EndpointInitializationException("UL10nForgeTranslate only allows http:// or https:// endpoints.");
            }
            try
            {
                context.SetTranslationDelay(_delaySeconds);
            }
            catch
            {
                try { context.SetTranslationDelay(0.1f); } catch { }
            }
            context.DisableSpamChecks();
            _friendlyName = "UL10nForge Fast (" + uri.Host + ")";

            // Eliminate TCP Nagle (40-200ms), HTTP 100-Continue extra RTT, and .NET's 2-conn loopback cap
            try
            {
                ServicePointManager.Expect100Continue = false;
                ServicePoint sp = ServicePointManager.FindServicePoint(uri);
                if (sp != null)
                {
                    if (sp.ConnectionLimit < 32) sp.ConnectionLimit = 32;
                    sp.Expect100Continue = false;
                    sp.UseNagleAlgorithm = false;
                }
            }
            catch
            {
            }
        }

        public override void OnCreateRequest(IHttpRequestCreationContext context)
        {
            string[] texts = context.UntranslatedTexts;
            if (texts == null || texts.Length == 0)
            {
                texts = new string[] { context.UntranslatedText ?? "" };
            }
            string jsonBody = EncodeTextsJson(texts);
            XUnityWebRequest req = new XUnityWebRequest("POST", _endpoint, jsonBody);
            req.Headers[HttpRequestHeader.ContentType] = "application/json; charset=utf-8";
            req.Headers[HttpRequestHeader.Accept] = "application/json";
            context.Complete(req);
        }

        public override void OnExtractTranslation(IHttpTranslationExtractionContext context)
        {
            try
            {
                string data = context.Response != null ? context.Response.Data : null;
                if (string.IsNullOrEmpty(data))
                {
                    context.Fail("Empty response from UL10nForge server.");
                    return;
                }

                string[] expected = context.UntranslatedTexts;
                int expectLen = (expected != null && expected.Length > 0) ? expected.Length : 1;

                string[] parsed = DecodeTranslationsJson(data);
                if (parsed == null)
                {
                    context.Fail("Invalid translation response from UL10nForge server.");
                    return;
                }

                if (parsed.Length != expectLen)
                {
                    // Pad or trim safely using originals so XUnity never hits its 5-error translator shutdown
                    string[] fixedArr = new string[expectLen];
                    for (int i = 0; i < expectLen; i++)
                    {
                        string fb = (expected != null && i < expected.Length) ? (expected[i] ?? "") : "";
                        fixedArr[i] = (i < parsed.Length && !string.IsNullOrEmpty(parsed[i])) ? parsed[i] : fb;
                    }
                    parsed = fixedArr;
                }

                if (expectLen == 1)
                {
                    context.Complete(parsed[0] ?? "");
                }
                else
                {
                    context.Complete(parsed);
                }
            }
            catch (Exception ex)
            {
                context.Fail("UL10nForge response parse error: " + ex.Message);
            }
        }

        // ── Zero-Dependency RFC 8259 JSON Codec (.NET 2.0/3.5 safe) ─────────

        private static string EncodeTextsJson(string[] texts)
        {
            StringBuilder sb = new StringBuilder(64 + texts.Length * 48);
            sb.Append("{\"texts\":[");
            for (int i = 0; i < texts.Length; i++)
            {
                if (i > 0) sb.Append(',');
                AppendJsonString(sb, texts[i] ?? "");
            }
            sb.Append("]}");
            return sb.ToString();
        }

        private static void AppendJsonString(StringBuilder sb, string s)
        {
            sb.Append('"');
            for (int i = 0; i < s.Length; i++)
            {
                char c = s[i];
                if (c == '"') sb.Append("\\\"");
                else if (c == '\\') sb.Append("\\\\");
                else if (c == '\b') sb.Append("\\b");
                else if (c == '\f') sb.Append("\\f");
                else if (c == '\n') sb.Append("\\n");
                else if (c == '\r') sb.Append("\\r");
                else if (c == '\t') sb.Append("\\t");
                else if (c < 0x20 || c == '\u2028' || c == '\u2029')
                {
                    sb.Append("\\u");
                    sb.Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
                }
                else if (char.IsHighSurrogate(c))
                {
                    if (i + 1 < s.Length && char.IsLowSurrogate(s[i + 1]))
                    {
                        sb.Append(c);
                        sb.Append(s[++i]);
                    }
                    else
                    {
                        sb.Append("\\uFFFD");
                    }
                }
                else if (char.IsLowSurrogate(c))
                {
                    sb.Append("\\uFFFD");
                }
                else
                {
                    sb.Append(c);
                }
            }
            sb.Append('"');
        }

        private static bool Consume(string data, ref int pos, string token)
        {
            while (pos < data.Length && char.IsWhiteSpace(data[pos])) pos++;
            if (pos + token.Length > data.Length ||
                string.CompareOrdinal(data, pos, token, 0, token.Length) != 0) return false;
            pos += token.Length;
            return true;
        }

        private static string[] DecodeTranslationsJson(string json)
        {
            if (string.IsNullOrEmpty(json)) return null;
            int i = 0;
            int n = json.Length;
            if (json[0] == '\uFEFF') i++;
            if (!Consume(json, ref i, "{") || !Consume(json, ref i, "\"translations\"") ||
                !Consume(json, ref i, ":") || !Consume(json, ref i, "[")) return null;
            List<string> items = new List<string>();
            while (i < n)
            {
                if (Consume(json, ref i, "]"))
                {
                    if (!Consume(json, ref i, "}") || json.Substring(i).Trim().Length != 0) return null;
                    return items.ToArray();
                }
                if (items.Count > 0 && !Consume(json, ref i, ",")) return null;
                if (!Consume(json, ref i, "")) return null;
                if (i >= n || json[i] != '"')
                {
                    return null;
                }
                i++; // skip opening quote
                StringBuilder sb = new StringBuilder();
                bool closed = false;
                while (i < n)
                {
                    char c = json[i++];
                    if (c == '"')
                    {
                        closed = true;
                        break;
                    }
                    if (c < 0x20) return null;
                    if (c == '\\' && i < n)
                    {
                        char esc = json[i++];
                        if (esc == '"') sb.Append('"');
                        else if (esc == '\\') sb.Append('\\');
                        else if (esc == '/') sb.Append('/');
                        else if (esc == 'b') sb.Append('\b');
                        else if (esc == 'f') sb.Append('\f');
                        else if (esc == 'n') sb.Append('\n');
                        else if (esc == 'r') sb.Append('\r');
                        else if (esc == 't') sb.Append('\t');
                        else if (esc == 'u' && i + 4 <= n)
                        {
                            string hex = json.Substring(i, 4);
                            int code;
                            if (int.TryParse(hex, NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out code))
                            {
                                sb.Append((char)code);
                                i += 4;
                            }
                            else return null;
                        }
                        else
                        {
                            return null;
                        }
                    }
                    else
                    {
                        sb.Append(c);
                    }
                }
                if (!closed) return null;
                items.Add(sb.ToString());
            }
            return null;
        }
    }
}
