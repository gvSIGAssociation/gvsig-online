<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="1.0.0">
  <sld:NamedLayer>
    <sld:Name>test_layer</sld:Name>
    <sld:UserStyle>
      <sld:Name>newsym_line_caps_offset</sld:Name>
      <sld:Title>newsym_line_caps_offset title</sld:Title>
      <sld:FeatureTypeStyle>
        <sld:Rule>
          <sld:Name>newsym_r</sld:Name>
          <sld:Title>newsym_r</sld:Title>
          <sld:LineSymbolizer>
            <sld:Stroke>
              <sld:CssParameter name="stroke">#333333</sld:CssParameter>
              <sld:CssParameter name="stroke-width">2</sld:CssParameter>
              <sld:CssParameter name="stroke-opacity">1.0</sld:CssParameter>
              <sld:CssParameter name="stroke-dasharray">10 5</sld:CssParameter>
              <sld:CssParameter name="stroke-linecap">round</sld:CssParameter>
              <sld:CssParameter name="stroke-linejoin">bevel</sld:CssParameter>
              <sld:CssParameter name="stroke-dashoffset">5</sld:CssParameter>
            </sld:Stroke>
            <sld:PerpendicularOffset>6</sld:PerpendicularOffset>
            <sld:VendorOption name="gvsigol-symbol">{"columns":{"stroke":"#333333","stroke_dash_array":"10 5","stroke_opacity":1.0,"stroke_width":2},"kind":"line","options":{"end":null,"line":true,"marks":null,"start":null,"stroke":{"dash_offset":5,"linecap":"round","linejoin":"bevel","offset":6},"v":1},"parts":1,"v":1}</sld:VendorOption>
          </sld:LineSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
